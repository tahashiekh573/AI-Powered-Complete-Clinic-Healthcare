"""Appointment scheduling with conflict prevention, calendar views and lifecycle management."""
from datetime import date, datetime, time, timedelta

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field, model_validator
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.deps import CurrentUser, get_scoped, require
from app.models import Appointment, Department, Doctor, Patient, Service
from app.schemas.common import page_of, paginate
from app.services.appointments import STATUSES, TYPES, appt_out, change_status, log_event, notify_patient
from app.services.audit import activity
from app.services.clinic import clinic_now, clinic_settings
from app.services.scheduling import validate_booking

router = APIRouter(prefix="/appointments", tags=["Appointments"])


class AppointmentIn(BaseModel):
    patient_id: int
    doctor_id: int
    department_id: int | None = None
    service_id: int | None = None
    date: date
    time: time
    duration_minutes: int | None = Field(default=None, ge=5, le=480)
    appointment_type: str = "consultation"
    reason: str = Field(default="", max_length=2000)
    notes: str = Field(default="", max_length=4000)
    status: str = Field(default="pending", pattern="^(pending|confirmed)$")
    send_notification: bool = True

    @model_validator(mode="after")
    def _type(self):
        if self.appointment_type not in TYPES or self.appointment_type == "walk_in":
            raise ValueError(f"Appointment type must be one of: {', '.join(t for t in TYPES if t != 'walk_in')}")
        return self


class AppointmentUpdateIn(BaseModel):
    department_id: int | None = None
    service_id: int | None = None
    appointment_type: str | None = None
    reason: str | None = Field(default=None, max_length=2000)
    notes: str | None = Field(default=None, max_length=4000)


class RescheduleIn(BaseModel):
    date: date
    time: time
    doctor_id: int | None = None
    duration_minutes: int | None = Field(default=None, ge=5, le=480)
    reason: str = Field(default="", max_length=300)
    send_notification: bool = True


class StatusIn(BaseModel):
    status: str
    reason: str = Field(default="", max_length=300)
    send_notification: bool = True


def _filters(stmt, cu, start, end, status, doctor_id, patient_id, department_id, appointment_type, search):
    stmt = stmt.where(Appointment.clinic_id == cu.clinic_id)
    if start:
        stmt = stmt.where(Appointment.starts_at >= datetime.combine(start, time.min))
    if end:
        stmt = stmt.where(Appointment.starts_at <= datetime.combine(end, time.max))
    if status:
        stmt = stmt.where(Appointment.status.in_(status.split(",")))
    if doctor_id:
        stmt = stmt.where(Appointment.doctor_id == doctor_id)
    if patient_id:
        stmt = stmt.where(Appointment.patient_id == patient_id)
    if department_id:
        stmt = stmt.where(Appointment.department_id == department_id)
    if appointment_type:
        stmt = stmt.where(Appointment.appointment_type == appointment_type)
    if search:
        like = f"%{search.strip()}%"
        stmt = stmt.join(Patient, Patient.id == Appointment.patient_id).where(or_(
            Patient.first_name.ilike(like), Patient.last_name.ilike(like), Patient.patient_code.ilike(like),
            Patient.phone.ilike(like), (Patient.first_name + " " + Patient.last_name).ilike(like), Appointment.reason.ilike(like)))
    return stmt


@router.get("/meta")
def meta(cu: CurrentUser = Depends(require("appointments.view"))):
    cfg = clinic_settings(cu.clinic)["appointments"]
    return {"statuses": STATUSES, "types": TYPES, "default_duration": cfg["default_duration"],
            "slot_interval": cfg["slot_interval"], "today": clinic_now(cu.clinic).date().isoformat(),
            "now": clinic_now(cu.clinic).isoformat(timespec="minutes")}


@router.get("")
def list_appointments(
    start: date | None = None, end: date | None = None, status: str | None = None, doctor_id: int | None = None,
    patient_id: int | None = None, department_id: int | None = None, appointment_type: str | None = None,
    search: str | None = Query(None, max_length=100), sort: str = Query("starts_at", pattern="^(starts_at|created_at|status)$"),
    order: str = Query("asc", pattern="^(asc|desc)$"), page: int = 1, page_size: int = 20,
    cu: CurrentUser = Depends(require("appointments.view")), db: Session = Depends(get_db),
):
    stmt = _filters(select(Appointment), cu, start, end, status, doctor_id, patient_id, department_id, appointment_type, search)
    col = getattr(Appointment, sort)
    stmt = stmt.order_by(col.asc() if order == "asc" else col.desc(), Appointment.id)
    rows, total, pages = paginate(db, stmt, page, page_size)
    return page_of([appt_out(a) for a in rows], total, page, page_size, pages)


@router.get("/calendar")
def calendar(start: date, end: date, doctor_id: int | None = None, status: str | None = None,
             cu: CurrentUser = Depends(require("appointments.view")), db: Session = Depends(get_db)):
    if (end - start).days > 62:
        raise HTTPException(422, "Calendar range is limited to 62 days.")
    stmt = _filters(select(Appointment), cu, start, end, status, doctor_id, None, None, None, None).order_by(Appointment.starts_at)
    return [appt_out(a) for a in db.execute(stmt).scalars()]


def _resolve_refs(db: Session, cu: CurrentUser, data) -> tuple[Patient | None, Doctor | None]:
    patient = get_scoped(db, Patient, data.patient_id, cu, "Patient") if getattr(data, "patient_id", None) else None
    doctor = get_scoped(db, Doctor, data.doctor_id, cu, "Doctor") if getattr(data, "doctor_id", None) else None
    if getattr(data, "department_id", None):
        get_scoped(db, Department, data.department_id, cu, "Department")
    if getattr(data, "service_id", None):
        svc = get_scoped(db, Service, data.service_id, cu, "Service")
        if not svc.is_active:
            raise HTTPException(422, f"The service '{svc.name}' is inactive.")
    return patient, doctor


@router.post("", status_code=201)
def book(data: AppointmentIn, cu: CurrentUser = Depends(require("appointments.manage")), db: Session = Depends(get_db)):
    patient, doctor = _resolve_refs(db, cu, data)
    if patient.status != "active":
        raise HTTPException(409, "This patient is archived. Restore the patient before booking.")
    cfg = clinic_settings(cu.clinic)["appointments"]
    duration = data.duration_minutes or (db.get(Service, data.service_id).duration_minutes if data.service_id else None) \
        or doctor.slot_duration or cfg["default_duration"]
    start = datetime.combine(data.date, data.time)
    end = validate_booking(db, cu.clinic, doctor, patient.id, start, duration)
    a = Appointment(
        clinic_id=cu.clinic_id, patient_id=patient.id, doctor_id=doctor.id,
        department_id=data.department_id or doctor.department_id, service_id=data.service_id,
        starts_at=start, ends_at=end, duration_minutes=duration, appointment_type=data.appointment_type,
        reason=data.reason.strip(), notes=data.notes.strip(), status=data.status, created_by_id=cu.id,
    )
    db.add(a)
    db.flush()
    log_event(a, cu, "created", "", a.status, f"Booked for {start:%d %b %Y %H:%M}")
    if data.send_notification:
        notify_patient(db, cu.clinic, a, "appointment_confirmation")
    activity(db, cu, "appointment.created", f"Appointment booked for {patient.full_name} with {doctor.full_name} on {start:%d %b %H:%M}",
             "appointment", a.id)
    db.commit()
    db.refresh(a)
    return appt_out(a, True)


@router.get("/{appointment_id}")
def get_appointment(appointment_id: int, cu: CurrentUser = Depends(require("appointments.view")), db: Session = Depends(get_db)):
    return appt_out(get_scoped(db, Appointment, appointment_id, cu, "Appointment"), True)


@router.put("/{appointment_id}")
def update_appointment(appointment_id: int, data: AppointmentUpdateIn, cu: CurrentUser = Depends(require("appointments.manage")),
                       db: Session = Depends(get_db)):
    a = get_scoped(db, Appointment, appointment_id, cu, "Appointment")
    _resolve_refs(db, cu, data)
    if data.appointment_type and data.appointment_type not in TYPES:
        raise HTTPException(422, "Invalid appointment type.")
    for k, v in data.model_dump(exclude_unset=True).items():
        setattr(a, k, v.strip() if isinstance(v, str) else v)
    log_event(a, cu, "updated", details="Details updated")
    activity(db, cu, "appointment.updated", f"Appointment for {a.patient.full_name} updated", "appointment", a.id)
    db.commit()
    db.refresh(a)
    return appt_out(a, True)


@router.post("/{appointment_id}/reschedule")
def reschedule(appointment_id: int, data: RescheduleIn, cu: CurrentUser = Depends(require("appointments.manage")), db: Session = Depends(get_db)):
    a = get_scoped(db, Appointment, appointment_id, cu, "Appointment")
    if a.status not in ("pending", "confirmed", "cancelled", "no_show"):
        raise HTTPException(409, f"A {a.status.replace('_', ' ')} appointment cannot be rescheduled.")
    doctor = get_scoped(db, Doctor, data.doctor_id, cu, "Doctor") if data.doctor_id else a.doctor
    duration = data.duration_minutes or a.duration_minutes
    start = datetime.combine(data.date, data.time)
    end = validate_booking(db, cu.clinic, doctor, a.patient_id, start, duration, exclude_id=a.id)
    old = a.starts_at
    old_status = a.status
    a.starts_at, a.ends_at, a.duration_minutes, a.doctor_id = start, end, duration, doctor.id
    a.doctor = doctor
    a.reminders_sent = []
    if a.status in ("cancelled", "no_show"):
        a.status, a.cancellation_reason = "pending", ""
    log_event(a, cu, "rescheduled", old_status, a.status,
              f"Moved from {old:%d %b %Y %H:%M} to {start:%d %b %Y %H:%M}" + (f" — {data.reason}" if data.reason else ""))
    if data.send_notification:
        notify_patient(db, cu.clinic, a, "appointment_rescheduled")
    activity(db, cu, "appointment.updated", f"Appointment for {a.patient.full_name} rescheduled to {start:%d %b %H:%M}", "appointment", a.id)
    db.commit()
    db.refresh(a)
    return appt_out(a, True)


@router.post("/{appointment_id}/status")
def set_status(appointment_id: int, data: StatusIn, cu: CurrentUser = Depends(require("appointments.manage")), db: Session = Depends(get_db)):
    a = get_scoped(db, Appointment, appointment_id, cu, "Appointment")
    if data.status == "no_show" and a.starts_at > clinic_now(cu.clinic):
        raise HTTPException(409, "An appointment can only be marked as no-show after its start time.")
    change_status(db, cu, a, data.status, data.reason, data.send_notification)
    db.commit()
    db.refresh(a)
    return appt_out(a, True)


@router.delete("/{appointment_id}")
def delete_appointment(appointment_id: int, cu: CurrentUser = Depends(require("appointments.manage", "settings.manage")),
                       db: Session = Depends(get_db)):
    a = get_scoped(db, Appointment, appointment_id, cu, "Appointment")
    if a.status not in ("cancelled", "pending"):
        raise HTTPException(409, "Only pending or cancelled appointments can be deleted. Cancel it first.")
    activity(db, cu, "appointment.deleted", f"Appointment for {a.patient.full_name} deleted", "appointment", a.id)
    db.delete(a)
    db.commit()
    return {"message": "Appointment deleted."}


@router.get("/upcoming/list")
def upcoming(days: int = Query(7, ge=1, le=60), limit: int = Query(10, ge=1, le=100),
             cu: CurrentUser = Depends(require("appointments.view")), db: Session = Depends(get_db)):
    now = clinic_now(cu.clinic)
    rows = db.execute(select(Appointment).where(
        Appointment.clinic_id == cu.clinic_id, Appointment.starts_at >= now, Appointment.starts_at <= now + timedelta(days=days),
        Appointment.status.in_(["pending", "confirmed"])).order_by(Appointment.starts_at).limit(limit)).scalars()
    return [appt_out(a) for a in rows]
