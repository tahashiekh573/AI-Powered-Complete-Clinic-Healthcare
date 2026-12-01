"""Subscription plans, usage and limits. Payments stay disabled until a provider is configured."""
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.database import get_db
from app.core.deps import CurrentUser, require
from app.models import SubscriptionInvoice
from app.services.audit import audit, notify_roles
from app.services.clinic import PLANS, subscription_state, usage

router = APIRouter(prefix="/subscription", tags=["Subscription"])


class PlanIn(BaseModel):
    plan: str


@router.get("")
def get_subscription(cu: CurrentUser = Depends(require("settings.view")), db: Session = Depends(get_db)):
    sub = subscription_state(db, cu.clinic_id)
    db.commit()
    history = db.execute(select(SubscriptionInvoice).where(SubscriptionInvoice.clinic_id == cu.clinic_id)
                         .order_by(SubscriptionInvoice.created_at.desc())).scalars()
    plan = PLANS.get(sub.plan if sub else "free_trial")
    return {
        "plan": sub.plan if sub else "free_trial", "plan_name": plan["name"], "status": sub.status if sub else "trialing",
        "trial_ends_at": sub.trial_ends_at if sub else None, "current_period_end": sub.current_period_end if sub else None,
        "pending_plan": sub.pending_plan if sub else None,
        "usage": usage(db, cu.clinic_id), "limits": plan["limits"],
        "plans": [{"key": k, **v} for k, v in PLANS.items()],
        "billing_history": [{"id": h.id, "plan": h.plan, "amount": float(h.amount), "currency": h.currency, "status": h.status,
                             "period_start": h.period_start, "period_end": h.period_end, "created_at": h.created_at} for h in history],
        "payments_enabled": settings.payments_configured,
        "can_manage": cu.has("subscription.manage"),
    }


@router.post("/upgrade")
def upgrade(data: PlanIn, cu: CurrentUser = Depends(require("subscription.manage")), db: Session = Depends(get_db)):
    if data.plan not in PLANS or data.plan == "free_trial":
        raise HTTPException(422, "Choose a valid paid plan: basic, professional or enterprise.")
    sub = subscription_state(db, cu.clinic_id)
    if not settings.payments_configured:
        # Record the request so the platform team can follow up, but never fake a successful upgrade.
        if sub:
            sub.pending_plan = data.plan
        audit(db, cu, "subscription.upgrade_requested", "clinic", cu.clinic_id, {"plan": data.plan})
        notify_roles(db, cu.clinic_id, ["owner"], "Upgrade request recorded",
                     f"Online payments are not yet enabled. Your request for the {PLANS[data.plan]['name']} plan was recorded; "
                     "the platform team will contact you.", "subscription", "/subscription")
        db.commit()
        raise HTTPException(503, "Online subscription payments are disabled until a payment provider is configured. "
                                 f"Your request for the {PLANS[data.plan]['name']} plan has been recorded and no charge was made.")
    raise HTTPException(501, "The configured payment provider integration is not implemented in this build.")


@router.post("/cancel-request")
def cancel_pending(cu: CurrentUser = Depends(require("subscription.manage")), db: Session = Depends(get_db)):
    sub = subscription_state(db, cu.clinic_id)
    if sub:
        sub.pending_plan = None
    db.commit()
    return {"message": "Pending plan request cleared."}
