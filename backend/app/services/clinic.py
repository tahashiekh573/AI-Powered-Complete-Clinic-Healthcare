"""Clinic-level helpers: merged settings, local time, sequence numbers and plan limits."""
import copy
import re
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from fastapi import HTTPException, status
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.config import settings as app_settings
from app.models import DEFAULT_CLINIC_SETTINGS, Clinic, Doctor, Patient, Subscription, User
from app.models.base import utcnow

PLANS: dict[str, dict] = {
    "free_trial": {
        "name": "Free Trial", "price": 0, "interval": "14 days",
        "limits": {"doctors": 3, "staff": 10, "patients": 500},
        "features": ["All core modules", "Taha AI Assistant", "Email reminders", "Community support"],
    },
    "basic": {
        "name": "Basic", "price": 29, "interval": "month",
        "limits": {"doctors": 3, "staff": 10, "patients": 2000},
        "features": ["Patients, appointments & billing", "Email reminders", "Standard reports", "Email support"],
    },
    "professional": {
        "name": "Professional", "price": 79, "interval": "month",
        "limits": {"doctors": 15, "staff": 50, "patients": 20000},
        "features": ["Everything in Basic", "Taha AI Assistant", "SMS & WhatsApp reminders", "Inventory", "Advanced analytics", "Priority support"],
    },
    "enterprise": {
        "name": "Enterprise", "price": 199, "interval": "month",
        "limits": {"doctors": None, "staff": None, "patients": None},
        "features": ["Everything in Professional", "Unlimited doctors & staff", "Multi-branch ready", "Dedicated success manager", "Custom integrations"],
    },
}

TRIAL_DAYS = 14

PAYMENT_METHOD_LABELS = {
    "cash": "Cash", "card": "Card (Debit/Credit)", "bank_transfer": "Bank Transfer", "jazzcash": "JazzCash",
    "easypaisa": "EasyPaisa", "sadapay": "SadaPay", "nayapay": "NayaPay", "raast": "Raast", "cheque": "Cheque", "other": "Other",
}


def method_label(method: str) -> str:
    return PAYMENT_METHOD_LABELS.get(method, method.replace("_", " ").title())


def deep_merge(base: dict, override: dict) -> dict:
    out = copy.deepcopy(base)
    for k, v in (override or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = deep_merge(out[k], v)
        else:
            out[k] = v
    return out


def clinic_settings(clinic: Clinic) -> dict:
    return deep_merge(DEFAULT_CLINIC_SETTINGS, clinic.settings or {})


def clinic_tz(clinic: Clinic) -> ZoneInfo | timezone:
    try:
        return ZoneInfo(clinic.timezone or "UTC")
    except (ZoneInfoNotFoundError, ValueError):
        return timezone.utc


def clinic_now(clinic: Clinic) -> datetime:
    """Current wall-clock time in the clinic's time zone, as a naive datetime (matches stored appointment times)."""
    return datetime.now(clinic_tz(clinic)).replace(tzinfo=None)


def local_to_utc(clinic: Clinic, local: datetime) -> datetime:
    return local.replace(tzinfo=clinic_tz(clinic)).astimezone(timezone.utc).replace(tzinfo=None)


def slugify(text: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")
    return s[:200] or "clinic"


def unique_slug(db: Session, name: str) -> str:
    base = slugify(name)
    slug, n = base, 1
    while db.execute(select(Clinic.id).where(Clinic.slug == slug)).first():
        n += 1
        slug = f"{base}-{n}"
    return slug


def _lock_clinic(db: Session, clinic_id: int) -> Clinic:
    stmt = select(Clinic).where(Clinic.id == clinic_id)
    if not app_settings.is_sqlite:
        stmt = stmt.with_for_update()
    return db.execute(stmt).scalar_one()


def next_patient_code(db: Session, clinic_id: int) -> str:
    clinic = _lock_clinic(db, clinic_id)
    clinic.patient_seq = (clinic.patient_seq or 0) + 1
    return f"PT-{clinic.patient_seq:06d}"


def next_invoice_number(db: Session, clinic_id: int) -> str:
    clinic = _lock_clinic(db, clinic_id)
    clinic.invoice_seq = (clinic.invoice_seq or 0) + 1
    prefix = clinic_settings(clinic)["billing"].get("invoice_prefix") or "INV"
    return f"{prefix}-{clinic_now(clinic).year}-{clinic.invoice_seq:05d}"


def new_trial_subscription(clinic_id: int) -> Subscription:
    now = utcnow()
    return Subscription(
        clinic_id=clinic_id, plan="free_trial", status="trialing",
        trial_ends_at=now + timedelta(days=TRIAL_DAYS), current_period_end=now + timedelta(days=TRIAL_DAYS),
    )


def subscription_state(db: Session, clinic_id: int) -> Subscription | None:
    sub = db.execute(select(Subscription).where(Subscription.clinic_id == clinic_id)).scalar_one_or_none()
    if sub and sub.status == "trialing" and sub.trial_ends_at and sub.trial_ends_at < utcnow():
        sub.status = "expired"
    return sub


def usage(db: Session, clinic_id: int) -> dict[str, int]:
    return {
        "doctors": db.scalar(select(func.count(Doctor.id)).where(Doctor.clinic_id == clinic_id, Doctor.is_active.is_(True))) or 0,
        "staff": db.scalar(select(func.count(User.id)).where(User.clinic_id == clinic_id, User.status != "inactive")) or 0,
        "patients": db.scalar(select(func.count(Patient.id)).where(Patient.clinic_id == clinic_id, Patient.status == "active")) or 0,
    }


def enforce_plan_limit(db: Session, clinic_id: int, resource: str) -> None:
    sub = subscription_state(db, clinic_id)
    plan = PLANS.get(sub.plan if sub else "free_trial", PLANS["free_trial"])
    if sub and sub.status in ("expired", "cancelled"):
        raise HTTPException(
            status.HTTP_402_PAYMENT_REQUIRED,
            "Your subscription is not active. Open Settings → Subscription to choose a plan.",
        )
    limit = plan["limits"].get(resource)
    if limit is None:
        return
    if usage(db, clinic_id)[resource] >= limit:
        raise HTTPException(
            status.HTTP_402_PAYMENT_REQUIRED,
            f"Your {plan['name']} plan allows up to {limit} {resource}. Upgrade your plan on the Subscription page to add more.",
        )
