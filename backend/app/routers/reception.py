"""Front desk: walk-ins, check-in, live waiting queue and doctor notifications."""
from datetime import datetime, time, timedelta

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.deps import CurrentUser, get_scoped, require
from app.models import Appointment, Doctor, Patient
from app.models.base import utcnow
from app.routers.patients import PatientIn, create_patient_record
from app.services.appointments import appt_out, change_status, log_event, next_queue_number
from app.services.audit import activity, notify_user
from app.services.clinic import clinic_now

router = APIRouter(prefix="/reception", tags=["Reception"])


class WalkInIn(BaseModel):
    patient_id: int | None = None
    new_patient: PatientIn | None = None
    doctor_id: int
    reason: str = Field(default="", max_length=2000)
    duration_minutes: int = Field(default=15, ge=5, le=240)


class AssignDoctorIn(BaseModel):
    doctor_id: int


def _today_bounds(cu: CurrentUser) -> tuple[datetime, datetime, datetime]:
    now = clinic_now(cu.clinic)
    return datetime.combine(now.date(), time.min), datetime.combine(now.date(), time.max), now


def _wait_minutes(a: Appointment) -> int | None:
    if not a.checked_in_at:
        return None
    end = a.started_at or utcnow()
    return max(0, int((end - a.checked_in_at).total_seconds() // 60))


@router.get("/today")
def today(cu: CurrentUser = Depends(require("appointments.view")), db: Session = Depends(get_db)):
    start, end, now = _today_bounds(cu)
    rows = db.execute(select(Appointment).where(Appointment.clinic_id == cu.clinic_id, Appointment.starts_at >= start,
                                                Appointment.starts_at <= end).order_by(Appointment.starts_at)).scalars().all()
    counts = {s: 0 for s in ["pending", "confirmed", "checked_in", "in_progress", "completed", "cancelled", "no_show"]}
    for a in rows:
        counts[a.status] = counts.get(a.status, 0) + 1
    late = [a for a in rows if a.status in ("pending", "confirmed") and a.starts_at < now - timedelta(minutes=15)]
    return {
        "date": now.date().isoformat(), "now": now.isoformat(timespec="minutes"),
        "stats": {"total": len(rows), "expected": counts["pending"] + counts["confirmed"], "waiting": counts["checked_in"],
                  "in_consultation": counts["in_progress"], "completed": counts["completed"],
                  "cancelled": counts["cancelled"], "no_show": counts["no_show"], "late": len(late)},
        "appointments": [{**appt_out(a), "wait_minutes": _wait_minutes(a),
                          "is_late": a in late} for a in rows],
    }


@router.get("/queue")
def queue(cu: CurrentUser = Depends(require("appointments.view")), db: Session = Depends(get_db)):
    start, end, now = _today_bounds(cu)
    rows = db.execute(select(Appointment).where(
        Appointment.clinic_id == cu.clinic_id, Appointment.starts_at >= start, Appointment.starts_at <= end,
        Appointment.status.in_(["checked_in", "in_progress"])).order_by(Appointment.queue_number, Appointment.checked_in_at)).scalars().all()
    waiting = [a for a in rows if a.status == "checked_in"]
    serving = [a for a in rows if a.status == "in_progress"]
    by_doctor: dict[int, dict] = {}
    for a in rows:
        d = by_doctor.setdefault(a.doctor_id, {"doctor_id": a.doctor_id, "doctor_name": a.doctor.full_name, "color": a.doctor.color,
                                               "now_serving": None, "waiting": []})
        item = {**appt_out(a), "wait_minutes": _wait_minutes(a)}
        if a.status == "in_progress":
            d["now_serving"] = item
        else:
            d["waiting"].append(item)
    waits = [w for w in (_wait_minutes(a) for a in waiting) if w is not None]
    return {
        "updated_at": now.isoformat(timespec="seconds"),
        "stats": {"waiting": len(waiting), "in_consultation": len(serving),
                  "avg_wait_minutes": round(sum(waits) / len(waits)) if waits else 0, "longest_wait_minutes": max(waits) if waits else 0},
        "waiting": [{**appt_out(a), "wait_minutes": _wait_minutes(a)} for a in waiting],
        "serving": [{**appt_out(a), "wait_minutes": _wait_minutes(a)} for a in serving],
        "by_doctor": list(by_doctor.values()),
    }


@router.post("/walk-in", status_code=201)
def walk_in(data: WalkInIn, cu: CurrentUser = Depends(require("reception.manage", "appointments.manage")), db: Session = Depends(get_db)):
    if not data.patient_id and not data.new_patient:
        raise HTTPException(422, "Select an existing patient or enter details for a new patient.")
    doctor = get_scoped(db, Doctor, data.doctor_id, cu, "Doctor")
    if not doctor.is_active:
        raise HTTPException(409, f"{doctor.full_name} is inactive.")
    if data.patient_id:
        patient = get_scoped(db, Patient, data.patient_id, cu, "Patient")
        if patient.status != "active":
            raise HTTPException(409, "This patient is archived. Restore the patient first.")
    else:
        if not cu.has("patients.create"):
            raise HTTPException(403, "You do not have permission to register patients.")
        patient = create_patient_record(db, cu, data.new_patient, walk_in=True)
    now = clinic_now(cu.clinic).replace(second=0, microsecond=0)
    a = Appointment(clinic_id=cu.clinic_id, patient_id=patient.id, doctor_id=doctor.id, department_id=doctor.department_id,
                    starts_at=now, ends_at=now + timedelta(minutes=data.duration_minutes), duration_minutes=data.duration_minutes,
                    appointment_type="walk_in", status="checked_in", reason=data.reason.strip(), created_by_id=cu.id,
                    checked_in_at=utcnow(), queue_number=next_queue_number(db, cu.clinic))
    a.patient, a.doctor = patient, doctor
    db.add(a)
    db.flush()
    log_event(a, cu, "walk_in", "", "checked_in", "Walk-in registered at reception")
    if doctor.user_id:
        notify_user(db, cu.clinic_id, doctor.user_id, f"Walk-in patient: {patient.full_name}",
                    f"Queue #{a.queue_number}" + (f" · {a.reason}" if a.reason else ""), "arrival", "/reception/queue")
    activity(db, cu, "appointment.created", f"Walk-in {patient.full_name} added to queue #{a.queue_number} for {doctor.full_name}",
             "appointment", a.id)
    db.commit()
    db.refresh(a)
    return appt_out(a)


@router.post("/check-in/{appointment_id}")
def check_in(appointment_id: int, cu: CurrentUser = Depends(require("reception.manage")), db: Session = Depends(get_db)):
    a = get_scoped(db, Appointment, appointment_id, cu, "Appointment")
    if a.starts_at.date() != clinic_now(cu.clinic).date():
        raise HTTPException(409, f"This appointment is scheduled for {a.starts_at:%d %b %Y}. Only today's appointments can be checked in.")
    change_status(db, cu, a, "checked_in")
    db.commit()
    db.refresh(a)
    return appt_out(a)


@router.post("/queue/{appointment_id}/start")
def start_consultation(appointment_id: int, cu: CurrentUser = Depends(require("appointments.manage")), db: Session = Depends(get_db)):
    a = get_scoped(db, Appointment, appointment_id, cu, "Appointment")
    busy = db.execute(select(Appointment).where(Appointment.doctor_id == a.doctor_id, Appointment.status == "in_progress",
                                                Appointment.id != a.id)).scalars().first()
    if busy:
        raise HTTPException(409, f"{a.doctor.full_name} is still with {busy.patient.full_name}. Complete that consultation first.")
    change_status(db, cu, a, "in_progress")
    db.commit()
    db.refresh(a)
    return appt_out(a)


@router.post("/queue/{appointment_id}/complete")
def complete_consultation(appointment_id: int, cu: CurrentUser = Depends(require("appointments.manage")), db: Session = Depends(get_db)):
    a = get_scoped(db, Appointment, appointment_id, cu, "Appointment")
    change_status(db, cu, a, "completed")
    db.commit()
    db.refresh(a)
    return appt_out(a)


@router.post("/queue/{appointment_id}/assign-doctor")
def assign_doctor(appointment_id: int, data: AssignDoctorIn, cu: CurrentUser = Depends(require("reception.manage")), db: Session = Depends(get_db)):
    a = get_scoped(db, Appointment, appointment_id, cu, "Appointment")
    if a.status not in ("checked_in", "pending", "confirmed"):
        raise HTTPException(409, "Only waiting or upcoming appointments can be reassigned.")
    doctor = get_scoped(db, Doctor, data.doctor_id, cu, "Doctor")
    if not doctor.is_active:
        raise HTTPException(409, f"{doctor.full_name} is inactive.")
    old = a.doctor.full_name
    a.doctor_id, a.doctor = doctor.id, doctor
    log_event(a, cu, "doctor_reassigned", details=f"{old} → {doctor.full_name}")
    if doctor.user_id and a.status == "checked_in":
        notify_user(db, cu.clinic_id, doctor.user_id, f"Patient assigned: {a.patient.full_name}", f"Queue #{a.queue_number}", "arrival", "/reception/queue")
    activity(db, cu, "appointment.updated", f"{a.patient.full_name} reassigned from {old} to {doctor.full_name}", "appointment", a.id)
    db.commit()
    db.refresh(a)
    return appt_out(a)


@router.post("/notify-doctor/{appointment_id}")
def notify_doctor(appointment_id: int, cu: CurrentUser = Depends(require("reception.manage")), db: Session = Depends(get_db)):
    a = get_scoped(db, Appointment, appointment_id, cu, "Appointment")
    if not a.doctor.user_id:
        raise HTTPException(409, f"{a.doctor.full_name} does not have a user account, so in-app notifications can't be delivered. "
                                 "Invite the doctor from the Doctors page to enable this.")
    notify_user(db, cu.clinic_id, a.doctor.user_id, f"Patient waiting: {a.patient.full_name}",
                f"Queue #{a.queue_number or '-'} · checked in {_wait_minutes(a) or 0} min ago", "arrival", "/reception/queue")
    log_event(a, cu, "doctor_notified", details="Doctor notified by reception")
    db.commit()
    return {"message": f"{a.doctor.full_name} has been notified."}
