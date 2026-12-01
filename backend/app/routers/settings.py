"""Clinic settings & configuration, logo, integrations status and data export."""
import json
from datetime import datetime
from typing import Literal
from zoneinfo import available_timezones

from fastapi import APIRouter, Depends, File, HTTPException, UploadFile
from fastapi.responses import FileResponse, Response
from pydantic import BaseModel, EmailStr, Field, field_validator
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import settings as app_settings
from app.core.database import get_db
from app.core.deps import CurrentUser, require, require_clinic_user
from app.core.permissions import ROLE_LABELS, ROLE_PERMISSIONS, Role
from app.models import (
    Appointment, Department, Doctor, InventoryItem, Invoice, InvoiceItem, MedicalRecord, Patient, Payment, Service, Supplier, Task, User,
)
from app.models.base import utcnow
from app.schemas.auth import CLINIC_TYPES
from app.services import storage
from app.services.audit import activity, audit
from app.services.clinic import clinic_settings
from app.services.messaging import channel_status

router = APIRouter(tags=["Settings"])

_TZ = sorted(available_timezones())
HHMM = r"^([01]\d|2[0-3]):[0-5]\d$"


class ProfileIn(BaseModel):
    name: str = Field(min_length=2, max_length=200)
    clinic_type: str = "general"
    email: EmailStr | None = None
    phone: str = Field(default="", max_length=40)
    address: str = Field(default="", max_length=1000)
    city: str = Field(default="", max_length=120)
    country: str = Field(default="", max_length=120)
    website: str = Field(default="", max_length=255)
    timezone: str = "UTC"
    currency: str = Field(default="USD", min_length=3, max_length=3)

    @field_validator("timezone")
    @classmethod
    def _tz(cls, v):
        if v not in _TZ and v != "UTC":
            raise ValueError("Unknown time zone")
        return v

    @field_validator("clinic_type")
    @classmethod
    def _ct(cls, v):
        if v not in CLINIC_TYPES:
            raise ValueError("Invalid clinic type")
        return v


class DayHours(BaseModel):
    open: bool
    start: str = Field(pattern=HHMM)
    end: str = Field(pattern=HHMM)


class BusinessHoursIn(BaseModel):
    mon: DayHours
    tue: DayHours
    wed: DayHours
    thu: DayHours
    fri: DayHours
    sat: DayHours
    sun: DayHours


class AppointmentSettingsIn(BaseModel):
    default_duration: int = Field(ge=5, le=480)
    slot_interval: int = Field(ge=5, le=120)
    buffer_minutes: int = Field(ge=0, le=120)
    allow_overlap: bool = False
    min_notice_minutes: int = Field(ge=0, le=10080)
    max_days_ahead: int = Field(ge=1, le=730)


class NotificationSettingsIn(BaseModel):
    email_enabled: bool
    sms_enabled: bool
    whatsapp_enabled: bool
    reminder_hours_before: list[int] = Field(max_length=5)
    follow_up_days_after: int = Field(ge=0, le=365)
    payment_reminder_days: int = Field(ge=0, le=365)
    notify_doctor_on_check_in: bool = True

    @field_validator("reminder_hours_before")
    @classmethod
    def _hours(cls, v):
        if any(h < 1 or h > 336 for h in v):
            raise ValueError("Reminder hours must be between 1 and 336")
        return sorted(set(v), reverse=True)


class BillingSettingsIn(BaseModel):
    tax_rate: float = Field(ge=0, le=100)
    tax_label: str = Field(default="Tax", max_length=30)
    invoice_prefix: str = Field(default="INV", pattern=r"^[A-Z0-9]{1,8}$")
    payment_methods: list[str] = Field(min_length=1, max_length=15)
    payment_instructions: str = Field(default="", max_length=1000)
    invoice_footer: str = Field(default="", max_length=500)

    @field_validator("payment_methods")
    @classmethod
    def _methods(cls, v):
        cleaned = [m.strip().lower().replace(" ", "_") for m in v if m.strip()]
        if any(len(m) > 30 for m in cleaned):
            raise ValueError("Payment method names must be at most 30 characters")
        return list(dict.fromkeys(cleaned))


class SecuritySettingsIn(BaseModel):
    session_timeout_minutes: int = Field(ge=5, le=1440)
    password_min_length: int = Field(ge=8, le=64)


class AISettingsIn(BaseModel):
    enabled: bool
    allow_data_queries: bool


class PortalSettingsIn(BaseModel):
    listed: bool
    online_booking: bool
    about: str = Field(default="", max_length=1500)


class BackupSettingsIn(BaseModel):
    enabled: bool
    frequency: Literal["daily", "weekly", "monthly"]
    retention_days: int = Field(ge=1, le=3650)


SECTIONS = {"business_hours": BusinessHoursIn, "appointments": AppointmentSettingsIn, "notifications": NotificationSettingsIn,
            "billing": BillingSettingsIn, "security": SecuritySettingsIn, "ai": AISettingsIn, "backup": BackupSettingsIn,
            "portal": PortalSettingsIn}


def integrations() -> dict:
    ch = channel_status()
    return {
        "openai": {"configured": app_settings.ai_configured, "provider": app_settings.ai_provider_label,
                   "model": app_settings.ai_model if app_settings.ai_configured else None,
                   "setup": f"AI_PROVIDER={app_settings.ai_provider}: set {app_settings.ai_key_var} in backend/.env and restart the API."},
        "email": {"configured": ch["email"], "setup": "Set SMTP_HOST, SMTP_PORT, SMTP_USER, SMTP_PASSWORD and SMTP_FROM in backend/.env."},
        "sms": {"configured": ch["sms"], "setup": "Set TWILIO_ACCOUNT_SID, TWILIO_AUTH_TOKEN and TWILIO_SMS_FROM in backend/.env."},
        "whatsapp": {"configured": ch["whatsapp"], "provider": "Meta WhatsApp Cloud API" if app_settings.whatsapp_provider == "meta" else "Twilio",
                     "setup": ("Meta WhatsApp Cloud API: set META_WA_ACCESS_TOKEN and META_WA_PHONE_NUMBER_ID (and META_WA_TEMPLATE_NAME for reminders) "
                               "in backend/.env. Until then, use the WhatsApp click-to-chat buttons."
                               if app_settings.whatsapp_provider == "meta" else
                               "Set TWILIO_ACCOUNT_SID, TWILIO_AUTH_TOKEN and TWILIO_WHATSAPP_FROM (an approved WhatsApp sender).")},
        "payments": {"configured": app_settings.payments_configured,
                     "setup": "Subscription payments are disabled until a payment provider is configured (PAYMENT_PROVIDER, PAYMENT_PROVIDER_SECRET)."},
    }


def clinic_out(c) -> dict:
    return {"id": c.id, "name": c.name, "clinic_type": c.clinic_type, "email": c.email, "phone": c.phone, "address": c.address,
            "city": c.city, "country": c.country, "website": c.website, "timezone": c.timezone, "currency": c.currency,
            "has_logo": bool(c.logo_path), "logo_url": f"/api/files/clinic-logo/{c.id}" if c.logo_path else None,
            "is_demo": c.is_demo, "created_at": c.created_at}


@router.get("/settings")
def get_settings(cu: CurrentUser = Depends(require("settings.view")), db: Session = Depends(get_db)):
    return {"clinic": clinic_out(cu.clinic), "settings": clinic_settings(cu.clinic), "integrations": integrations(),
            "clinic_types": CLINIC_TYPES,
            "roles": [{"key": r.value, "label": ROLE_LABELS[r], "permissions": sorted(ROLE_PERMISSIONS[r])} for r in Role if r != Role.SUPER_ADMIN],
            "can_manage": cu.has("settings.manage")}


@router.get("/settings/timezones")
def timezones(_: CurrentUser = Depends(require_clinic_user)):
    return _TZ


@router.put("/settings/profile")
def update_profile(data: ProfileIn, cu: CurrentUser = Depends(require("settings.manage")), db: Session = Depends(get_db)):
    c = cu.clinic
    for k, v in data.model_dump().items():
        setattr(c, k, (v or "") if k != "currency" else v.upper())
    audit(db, cu, "settings.profile_updated", "clinic", c.id)
    activity(db, cu, "settings.updated", "Clinic profile updated", "clinic", c.id)
    db.commit()
    return clinic_out(c)


@router.put("/settings/{section}")
def update_section(section: str, payload: dict, cu: CurrentUser = Depends(require("settings.manage")), db: Session = Depends(get_db)):
    model = SECTIONS.get(section)
    if not model:
        raise HTTPException(404, "Unknown settings section.")
    if section in ("security", "backup") and cu.role not in ("owner", "super_admin"):
        raise HTTPException(403, "Only the clinic owner can change security and backup settings.")
    data = model.model_validate(payload).model_dump()
    if section == "business_hours":
        for day, h in data.items():
            if h["open"] and h["end"] <= h["start"]:
                raise HTTPException(422, f"{day.title()}: closing time must be after opening time.")
    c = cu.clinic
    current = dict(c.settings or {})
    current[section] = data
    c.settings = current  # reassign so SQLAlchemy detects the JSON change
    audit(db, cu, "settings.updated", "clinic", c.id, {"section": section})
    activity(db, cu, "settings.updated", f"{section.replace('_', ' ').title()} settings updated", "clinic", c.id)
    db.commit()
    return clinic_settings(c)


@router.get("/settings/integrations")
def get_integrations(_: CurrentUser = Depends(require("settings.view"))):
    return integrations()


@router.post("/settings/logo")
async def upload_logo(file: UploadFile = File(...), cu: CurrentUser = Depends(require("settings.manage")), db: Session = Depends(get_db)):
    rel, _, _ = await storage.save_upload(file, f"{cu.clinic_id}/branding", storage.IMAGE_TYPES)
    storage.delete(cu.clinic.logo_path)
    cu.clinic.logo_path = rel
    activity(db, cu, "settings.updated", "Clinic logo updated", "clinic", cu.clinic_id)
    db.commit()
    return clinic_out(cu.clinic)


@router.delete("/settings/logo")
def delete_logo(cu: CurrentUser = Depends(require("settings.manage")), db: Session = Depends(get_db)):
    storage.delete(cu.clinic.logo_path)
    cu.clinic.logo_path = None
    db.commit()
    return clinic_out(cu.clinic)


@router.get("/files/clinic-logo/{clinic_id}")
def get_logo(clinic_id: int, cu: CurrentUser = Depends(require_clinic_user)):
    if clinic_id != cu.clinic_id or not cu.clinic.logo_path:
        raise HTTPException(404, "Logo not found.")
    return FileResponse(storage.resolve(cu.clinic.logo_path), headers={"Cache-Control": "private, max-age=300"})


def _rows(db, model, cid, exclude=()):
    out = []
    for r in db.execute(select(model).where(model.clinic_id == cid)).scalars():
        out.append({c.name: getattr(r, c.name) for c in model.__table__.columns if c.name not in exclude})
    return out


@router.get("/settings/export")
def export_data(cu: CurrentUser = Depends(require("data.export")), db: Session = Depends(get_db)):
    """Full JSON export of the clinic's data (no password hashes, tokens or uploaded file contents)."""
    cid = cu.clinic_id
    data = {
        "exported_at": utcnow().isoformat(), "exported_by": cu.user.email, "clinic": clinic_out(cu.clinic),
        "settings": clinic_settings(cu.clinic),
        "users": _rows(db, User, cid, exclude=("password_hash", "failed_login_count", "locked_until")),
        "departments": _rows(db, Department, cid), "services": _rows(db, Service, cid), "doctors": _rows(db, Doctor, cid),
        "patients": _rows(db, Patient, cid), "appointments": _rows(db, Appointment, cid),
        "medical_records": _rows(db, MedicalRecord, cid), "invoices": _rows(db, Invoice, cid),
        "invoice_items": [{c.name: getattr(i, c.name) for c in InvoiceItem.__table__.columns}
                          for i in db.execute(select(InvoiceItem).join(Invoice).where(Invoice.clinic_id == cid)).scalars()],
        "payments": _rows(db, Payment, cid), "inventory_items": _rows(db, InventoryItem, cid), "suppliers": _rows(db, Supplier, cid),
        "tasks": _rows(db, Task, cid),
    }
    audit(db, cu, "data.exported", "clinic", cid)
    db.commit()
    body = json.dumps(data, default=lambda o: o.isoformat() if hasattr(o, "isoformat") else str(o), indent=1)
    return Response(body, media_type="application/json",
                    headers={"Content-Disposition": f'attachment; filename="clinic-export-{datetime.now():%Y%m%d-%H%M}.json"'})
