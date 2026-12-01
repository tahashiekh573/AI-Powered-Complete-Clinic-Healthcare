"""In-app notifications, patient message templates and the delivery log."""
from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.deps import CurrentUser, get_scoped, require, require_clinic_user
from app.models import MessageLog, MessageTemplate, Notification, Patient
from app.schemas.common import page_of, paginate
from app.services.audit import activity
from app.services.clinic import clinic_settings
from app.services.messaging import EVENTS, base_context, channel_status, deliver, ensure_default_templates, render

router = APIRouter(prefix="/notifications", tags=["Notifications"])


class TemplateIn(BaseModel):
    subject: str = Field(default="", max_length=200)
    body: str = Field(min_length=5, max_length=2000)
    is_active: bool = True


class TestMessageIn(BaseModel):
    channel: str = Field(pattern="^(email|sms|whatsapp)$")
    recipient: str = Field(min_length=5, max_length=255)


# ---------------------------------------------------------------- in-app

@router.get("")
def my_notifications(unread_only: bool = False, page: int = 1, page_size: int = 20, category: str | None = None,
                     cu: CurrentUser = Depends(require_clinic_user), db: Session = Depends(get_db)):
    stmt = select(Notification).where(Notification.user_id == cu.id, Notification.clinic_id == cu.clinic_id)
    if unread_only:
        stmt = stmt.where(Notification.is_read.is_(False))
    if category:
        stmt = stmt.where(Notification.category == category)
    rows, total, pages = paginate(db, stmt.order_by(Notification.created_at.desc()), page, page_size)
    unread = db.scalar(select(func.count(Notification.id)).where(Notification.user_id == cu.id, Notification.is_read.is_(False))) or 0
    data = page_of([{"id": n.id, "title": n.title, "body": n.body, "category": n.category, "link": n.link,
                     "is_read": n.is_read, "created_at": n.created_at} for n in rows], total, page, page_size, pages)
    data["unread"] = unread
    return data


@router.get("/unread-count")
def unread_count(cu: CurrentUser = Depends(require_clinic_user), db: Session = Depends(get_db)):
    return {"unread": db.scalar(select(func.count(Notification.id)).where(Notification.user_id == cu.id, Notification.is_read.is_(False))) or 0}


@router.post("/{notification_id}/read")
def mark_read(notification_id: int, cu: CurrentUser = Depends(require_clinic_user), db: Session = Depends(get_db)):
    n = db.get(Notification, notification_id)
    if not n or n.user_id != cu.id:
        raise HTTPException(404, "Notification not found.")
    n.is_read = True
    db.commit()
    return {"message": "Marked as read."}


@router.post("/read-all")
def mark_all_read(cu: CurrentUser = Depends(require_clinic_user), db: Session = Depends(get_db)):
    db.execute(update(Notification).where(Notification.user_id == cu.id, Notification.is_read.is_(False)).values(is_read=True))
    db.commit()
    return {"message": "All notifications marked as read."}


@router.delete("/{notification_id}")
def delete_notification(notification_id: int, cu: CurrentUser = Depends(require_clinic_user), db: Session = Depends(get_db)):
    n = db.get(Notification, notification_id)
    if not n or n.user_id != cu.id:
        raise HTTPException(404, "Notification not found.")
    db.delete(n)
    db.commit()
    return {"message": "Notification deleted."}


# ---------------------------------------------------------------- templates

@router.get("/templates")
def list_templates(cu: CurrentUser = Depends(require("notifications.manage")), db: Session = Depends(get_db)):
    ensure_default_templates(db, cu.clinic_id)
    db.commit()
    rows = db.execute(select(MessageTemplate).where(MessageTemplate.clinic_id == cu.clinic_id)
                      .order_by(MessageTemplate.event, MessageTemplate.channel)).scalars()
    return {
        "events": EVENTS, "channels": channel_status(),
        "variables": ["patient_name", "doctor_name", "date", "time", "clinic_name", "clinic_phone", "clinic_address",
                      "appointment_type", "invoice_number", "amount_due"],
        "templates": [{"id": t.id, "event": t.event, "event_label": EVENTS.get(t.event, t.event), "channel": t.channel,
                       "subject": t.subject, "body": t.body, "is_active": t.is_active, "updated_at": t.updated_at} for t in rows],
        "settings": clinic_settings(cu.clinic)["notifications"],
    }


@router.put("/templates/{template_id}")
def update_template(template_id: int, data: TemplateIn, cu: CurrentUser = Depends(require("notifications.manage")), db: Session = Depends(get_db)):
    t = get_scoped(db, MessageTemplate, template_id, cu, "Template")
    if t.channel == "email" and not data.subject.strip():
        raise HTTPException(422, "Email templates need a subject.")
    if t.channel == "sms" and len(data.body) > 640:
        raise HTTPException(422, "SMS templates should be at most 640 characters (4 SMS segments).")
    t.subject, t.body, t.is_active = data.subject.strip(), data.body.strip(), data.is_active
    activity(db, cu, "settings.updated", f"Message template '{EVENTS.get(t.event, t.event)}' ({t.channel}) updated", "template", t.id)
    db.commit()
    return {"id": t.id, "event": t.event, "channel": t.channel, "subject": t.subject, "body": t.body, "is_active": t.is_active}


@router.post("/templates/{template_id}/preview")
def preview_template(template_id: int, data: TemplateIn, cu: CurrentUser = Depends(require("notifications.manage")), db: Session = Depends(get_db)):
    get_scoped(db, MessageTemplate, template_id, cu, "Template")
    ctx = {**base_context(cu.clinic), "patient_name": "Ahmed Khan", "doctor_name": "Dr. Sara Ali", "date": "Mon, 07 Dec 2026",
           "time": "10:30 AM", "appointment_type": "consultation", "invoice_number": "INV-2026-00042",
           "amount_due": f"{cu.clinic.currency} 1,500.00"}
    return {"subject": render(data.subject, ctx), "body": render(data.body, ctx)}


@router.post("/test")
def send_test(data: TestMessageIn, cu: CurrentUser = Depends(require("notifications.manage")), db: Session = Depends(get_db)):
    """Send a real test message through the configured provider and report the provider's actual result."""
    row = MessageLog(clinic_id=cu.clinic_id, event="test", channel=data.channel, recipient=data.recipient.strip(),
                     subject=f"Test message from {cu.clinic.name}",
                     body=f"This is a test message from {cu.clinic.name} via Taha Clinic Management System.")
    db.add(row)
    deliver(row)
    db.commit()
    return {"status": row.status, "error": row.error,
            "message": "Test message sent." if row.status == "sent" else (row.error or "Delivery failed.")}


# ---------------------------------------------------------------- delivery log

@router.get("/deliveries")
def deliveries(status: str | None = None, channel: str | None = None, event: str | None = None,
               search: str | None = Query(None, max_length=100), page: int = 1, page_size: int = 25,
               cu: CurrentUser = Depends(require("notifications.manage")), db: Session = Depends(get_db)):
    stmt = select(MessageLog).where(MessageLog.clinic_id == cu.clinic_id)
    if status:
        stmt = stmt.where(MessageLog.status == status)
    if channel:
        stmt = stmt.where(MessageLog.channel == channel)
    if event:
        stmt = stmt.where(MessageLog.event == event)
    if search:
        stmt = stmt.where(MessageLog.recipient.ilike(f"%{search.strip()}%"))
    rows, total, pages = paginate(db, stmt.order_by(MessageLog.created_at.desc()), page, page_size)
    stats = dict(db.execute(select(MessageLog.status, func.count(MessageLog.id)).where(MessageLog.clinic_id == cu.clinic_id)
                            .group_by(MessageLog.status)).all())
    data = page_of([{"id": m.id, "event": m.event, "event_label": EVENTS.get(m.event, m.event.title()), "channel": m.channel,
                     "recipient": m.recipient, "subject": m.subject, "body": m.body, "status": m.status, "error": m.error,
                     "attempts": m.attempts, "scheduled_for": m.scheduled_for, "sent_at": m.sent_at, "created_at": m.created_at,
                     "patient_name": m.patient.full_name if m.patient else None} for m in rows], total, page, page_size, pages)
    data["stats"] = stats
    data["channels"] = channel_status()
    return data


@router.post("/deliveries/{log_id}/retry")
def retry(log_id: int, cu: CurrentUser = Depends(require("notifications.manage")), db: Session = Depends(get_db)):
    m = get_scoped(db, MessageLog, log_id, cu, "Message")
    if m.status == "sent":
        raise HTTPException(409, "This message was already delivered.")
    m.attempts = 0
    deliver(m)
    db.commit()
    return {"status": m.status, "error": m.error}


@router.post("/patients/{patient_id}/follow-up")
def send_follow_up(patient_id: int, cu: CurrentUser = Depends(require("appointments.manage")), db: Session = Depends(get_db)):
    from app.services.messaging import queue_patient_message
    p = get_scoped(db, Patient, patient_id, cu, "Patient")
    doctor = p.assigned_doctor.full_name if p.assigned_doctor else "your doctor"
    msgs = queue_patient_message(db, cu.clinic, p, "follow_up_reminder", {"doctor_name": doctor, "date": "", "time": ""})
    if not msgs:
        raise HTTPException(409, "No follow-up could be queued: the patient has no contact details for an enabled channel or has opted out.")
    db.commit()
    return {"message": f"Follow-up reminder queued on {', '.join(m.channel for m in msgs)}."}
