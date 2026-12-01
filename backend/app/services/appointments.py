"""Appointment lifecycle: status transitions, queue numbers, history and patient notifications."""
from datetime import datetime, time

from fastapi import HTTPException
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.deps import CurrentUser
from app.models import Appointment, AppointmentEvent, Clinic, Doctor
from app.models.base import utcnow
from app.services.audit import activity, notify_user
from app.services.clinic import clinic_now, clinic_settings
from app.services.messaging import queue_patient_message
from app.services.scheduler import appointment_context

STATUSES = ["pending", "confirmed", "checked_in", "in_progress", "completed", "cancelled", "no_show"]
STATUS_LABELS = {"pending": "Pending", "confirmed": "Confirmed", "checked_in": "Checked In", "in_progress": "In Progress",
                 "completed": "Completed", "cancelled": "Cancelled", "no_show": "No-Show"}
TYPES = ["consultation", "follow_up", "check_up", "procedure", "telehealth", "walk_in"]

TRANSITIONS: dict[str, set[str]] = {
    "pending": {"confirmed", "checked_in", "cancelled", "no_show"},
    "confirmed": {"pending", "checked_in", "cancelled", "no_show"},
    "checked_in": {"in_progress", "completed", "cancelled", "confirmed"},
    "in_progress": {"completed", "checked_in"},
    "completed": set(),
    "cancelled": {"pending"},
    "no_show": {"pending"},
}


def appt_out(a: Appointment, with_history: bool = False) -> dict:
    out = {
        "id": a.id, "patient_id": a.patient_id, "patient_name": a.patient.full_name, "patient_code": a.patient.patient_code,
        "patient_phone": a.patient.phone, "doctor_id": a.doctor_id, "doctor_name": a.doctor.full_name,
        "doctor_color": a.doctor.color, "department_id": a.department_id,
        "department_name": a.department.name if a.department else None,
        "service_id": a.service_id, "service_name": a.service.name if a.service else None,
        "starts_at": a.starts_at, "ends_at": a.ends_at, "duration_minutes": a.duration_minutes,
        "appointment_type": a.appointment_type, "status": a.status, "status_label": STATUS_LABELS.get(a.status, a.status),
        "reason": a.reason, "notes": a.notes, "source": a.source, "cancellation_reason": a.cancellation_reason, "queue_number": a.queue_number,
        "checked_in_at": a.checked_in_at, "started_at": a.started_at, "completed_at": a.completed_at,
        "created_at": a.created_at, "updated_at": a.updated_at, "allowed_transitions": sorted(TRANSITIONS.get(a.status, set())),
    }
    if with_history:
        out["history"] = [{"id": e.id, "event": e.event, "from_status": e.from_status, "to_status": e.to_status,
                           "details": e.details, "created_at": e.created_at,
                           "user_name": e.user.full_name if e.user else "System"} for e in a.history]
    return out


def log_event(a: Appointment, cu: CurrentUser | None, event: str, from_s: str = "", to_s: str = "", details: str = "") -> None:
    a.history.append(AppointmentEvent(user_id=cu.id if cu else None, event=event, from_status=from_s, to_status=to_s,
                                      details=details[:500]))


def next_queue_number(db: Session, clinic: Clinic, doctor_id: int | None = None) -> int:
    today = clinic_now(clinic).date()
    q = select(func.max(Appointment.queue_number)).where(
        Appointment.clinic_id == clinic.id,
        Appointment.checked_in_at.isnot(None),
        Appointment.starts_at >= datetime.combine(today, time.min),
        Appointment.starts_at <= datetime.combine(today, time.max))
    return (db.scalar(q) or 0) + 1


def notify_patient(db: Session, clinic: Clinic, a: Appointment, event: str) -> None:
    queue_patient_message(db, clinic, a.patient, event, appointment_context(a), appointment_id=a.id)


def change_status(db: Session, cu: CurrentUser, a: Appointment, new: str, reason: str = "", notify: bool = True) -> Appointment:
    if new not in STATUSES:
        raise HTTPException(422, f"Unknown status '{new}'.")
    old = a.status
    if new == old:
        return a
    if new not in TRANSITIONS.get(old, set()):
        allowed = ", ".join(STATUS_LABELS[s] for s in sorted(TRANSITIONS.get(old, set()))) or "none"
        raise HTTPException(409, f"Cannot change an appointment from {STATUS_LABELS[old]} to {STATUS_LABELS[new]}. "
                                 f"Allowed next statuses: {allowed}.")
    if new == "cancelled" and not reason.strip():
        raise HTTPException(422, "Please provide a cancellation reason.")
    clinic = cu.clinic
    now_local = clinic_now(clinic)
    a.status = new
    if new == "checked_in":
        a.checked_in_at = utcnow()
        if not a.queue_number:
            a.queue_number = next_queue_number(db, clinic)
        doctor: Doctor = a.doctor
        if doctor.user_id and clinic_settings(clinic)["notifications"].get("notify_doctor_on_check_in", True):
            notify_user(db, clinic.id, doctor.user_id, f"Patient arrived: {a.patient.full_name}",
                        f"Queue #{a.queue_number} · {a.starts_at:%H:%M} {a.appointment_type.replace('_', ' ')}", "arrival", "/reception/queue")
    elif new == "in_progress":
        a.started_at = utcnow()
    elif new == "completed":
        a.completed_at = utcnow()
        if not a.started_at:
            a.started_at = a.completed_at
    elif new == "cancelled":
        a.cancellation_reason = reason.strip()[:300]
        if notify and a.starts_at > now_local:
            notify_patient(db, clinic, a, "appointment_cancelled")
    elif new == "confirmed" and old == "pending" and notify:
        notify_patient(db, clinic, a, "appointment_confirmation")
    elif new == "pending":
        a.cancellation_reason = ""
    log_event(a, cu, "status_changed", old, new, reason)
    verb = {"checked_in": "checked in", "in_progress": "started", "no_show": "marked no-show"}.get(new, new)
    activity(db, cu, "appointment.updated", f"Appointment for {a.patient.full_name} {verb}", "appointment", a.id)
    return a
