"""Platform administration for Super Admins: tenants, subscriptions and status. No clinical data is exposed."""
from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.deps import CurrentUser, require_super_admin
from app.models import Clinic, Subscription, User
from app.services.audit import audit
from app.services.clinic import PLANS, new_trial_subscription, usage

router = APIRouter(prefix="/platform", tags=["Platform (Super Admin)"])


class ClinicStatusIn(BaseModel):
    is_active: bool


class SubscriptionIn(BaseModel):
    plan: str
    status: str
    current_period_end: datetime | None = None


@router.get("/stats")
def stats(_: CurrentUser = Depends(require_super_admin), db: Session = Depends(get_db)):
    by_plan = dict(db.execute(select(Subscription.plan, func.count(Subscription.id)).group_by(Subscription.plan)).all())
    return {"clinics": db.scalar(select(func.count(Clinic.id))) or 0,
            "active_clinics": db.scalar(select(func.count(Clinic.id)).where(Clinic.is_active.is_(True))) or 0,
            "users": db.scalar(select(func.count(User.id)).where(User.clinic_id.isnot(None))) or 0, "by_plan": by_plan}


@router.get("/clinics")
def clinics(_: CurrentUser = Depends(require_super_admin), db: Session = Depends(get_db)):
    out = []
    for c in db.execute(select(Clinic).order_by(Clinic.created_at.desc())).scalars():
        sub = c.subscription
        owner = db.execute(select(User).where(User.clinic_id == c.id, User.role == "owner")).scalars().first()
        out.append({"id": c.id, "name": c.name, "clinic_type": c.clinic_type, "is_active": c.is_active, "is_demo": c.is_demo,
                    "created_at": c.created_at, "owner_email": owner.email if owner else None,
                    "plan": sub.plan if sub else None, "status": sub.status if sub else None,
                    "pending_plan": sub.pending_plan if sub else None, "usage": usage(db, c.id)})
    return out


@router.post("/clinics/{clinic_id}/status")
def set_clinic_status(clinic_id: int, data: ClinicStatusIn, cu: CurrentUser = Depends(require_super_admin), db: Session = Depends(get_db)):
    c = db.get(Clinic, clinic_id)
    if not c:
        raise HTTPException(404, "Clinic not found.")
    c.is_active = data.is_active
    audit(db, cu, "platform.clinic_status", "clinic", c.id, {"active": data.is_active}, clinic_id=c.id)
    db.commit()
    return {"message": f"{c.name} {'activated' if c.is_active else 'suspended'}."}


@router.put("/clinics/{clinic_id}/subscription")
def set_subscription(clinic_id: int, data: SubscriptionIn, cu: CurrentUser = Depends(require_super_admin), db: Session = Depends(get_db)):
    if data.plan not in PLANS or data.status not in ("trialing", "active", "past_due", "cancelled", "expired"):
        raise HTTPException(422, "Invalid plan or status.")
    c = db.get(Clinic, clinic_id)
    if not c:
        raise HTTPException(404, "Clinic not found.")
    sub = c.subscription or new_trial_subscription(c.id)
    db.add(sub)
    sub.plan, sub.status, sub.pending_plan = data.plan, data.status, None
    if data.current_period_end:
        sub.current_period_end = data.current_period_end
    audit(db, cu, "platform.subscription_changed", "clinic", c.id, {"plan": data.plan, "status": data.status}, clinic_id=c.id)
    db.commit()
    return {"message": f"{c.name} is now on {PLANS[data.plan]['name']} ({data.status})."}
