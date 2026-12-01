"""Doctor management: profiles, schedules, time off, availability and performance."""
from datetime import date, datetime, time
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, EmailStr, Field, model_validator
from sqlalchemy import case, func, or_, select
from sqlalchemy.orm import Session, selectinload

from app.core.database import get_db
from app.core.deps import CurrentUser, get_scoped, require
from app.core.permissions import Role
from app.models import Appointment, Department, Doctor, DoctorSchedule, DoctorTimeOff, Invoice, Patient, User
from app.schemas.common import money, page_of, paginate
from app.services.audit import activity, audit
from app.services.clinic import clinic_now, enforce_plan_limit
from app.services.scheduling import WEEKDAYS, available_slots, working_windows
from app.services.staff import invite_user

router = APIRouter(prefix="/doctors", tags=["Doctors"])


class ScheduleSlot(BaseModel):
    weekday: int = Field(ge=0, le=6)
    start_time: time
    end_time: time

    @model_validator(mode="after")
    def _order(self):
        if self.end_time <= self.start_time:
            raise ValueError(f"{WEEKDAYS[self.weekday]}: end time must be after start time")
        return self


class DoctorIn(BaseModel):
    full_name: str = Field(min_length=2, max_length=200)
    email: EmailStr | None = None
    phone: str = Field(default="", max_length=40)
    department_id: int | None = None
    specialization: str = Field(default="", max_length=120)
    qualifications: str = Field(default="", max_length=2000)
    experience_years: int = Field(default=0, ge=0, le=70)
    consultation_fee: float = Field(default=0, ge=0, le=1_000_000)
    bio: str = Field(default="", max_length=4000)
    license_number: str = Field(default="", max_length=80)
    slot_duration: int = Field(default=30, ge=5, le=240)
    color: str = Field(default="#0ea5e9", pattern=r"^#[0-9a-fA-F]{6}$")
    gender: Literal["", "male", "female", "other"] = ""
    languages: str = Field(default="", max_length=200)
    is_active: bool = True
    schedules: list[ScheduleSlot] | None = None
    invite_user: bool = False


class ScheduleIn(BaseModel):
    slots: list[ScheduleSlot]


class TimeOffIn(BaseModel):
    starts_at: datetime
    ends_at: datetime
    reason: str = Field(default="", max_length=255)

    @model_validator(mode="after")
    def _order(self):
        if self.ends_at <= self.starts_at:
            raise ValueError("End must be after start")
        return self


def doctor_out(d: Doctor, extra: dict | None = None) -> dict:
    out = {
        "id": d.id, "full_name": d.full_name, "email": d.email, "phone": d.phone,
        "department_id": d.department_id, "department_name": d.department.name if d.department else None,
        "specialization": d.specialization, "qualifications": d.qualifications, "experience_years": d.experience_years,
        "consultation_fee": money(d.consultation_fee), "bio": d.bio, "license_number": d.license_number,
        "slot_duration": d.slot_duration, "color": d.color, "is_active": d.is_active, "user_id": d.user_id,
        "gender": d.gender, "languages": d.languages,
        "has_login": d.user_id is not None,
        "schedules": [{"id": s.id, "weekday": s.weekday, "start_time": s.start_time.strftime("%H:%M"),
                       "end_time": s.end_time.strftime("%H:%M")} for s in d.schedules],
        "working_days": sorted({WEEKDAYS[s.weekday][:3] for s in d.schedules}, key=lambda x: [w[:3] for w in WEEKDAYS].index(x)),
        "created_at": d.created_at,
    }
    if extra:
        out.update(extra)
    return out


def _replace_schedule(d: Doctor, slots: list[ScheduleSlot]) -> None:
    by_day: dict[int, list[ScheduleSlot]] = {}
    for s in slots:
        by_day.setdefault(s.weekday, []).append(s)
    for day, items in by_day.items():
        items.sort(key=lambda x: x.start_time)
        for a, b in zip(items, items[1:]):
            if b.start_time < a.end_time:
                raise HTTPException(422, f"{WEEKDAYS[day]}: working periods overlap.")
    d.schedules.clear()
    for s in slots:
        d.schedules.append(DoctorSchedule(weekday=s.weekday, start_time=s.start_time, end_time=s.end_time))


DEFAULT_WEEK = [ScheduleSlot(weekday=w, start_time=time(9), end_time=time(17)) for w in range(5)]


@router.get("")
def list_doctors(
    search: str | None = Query(None, max_length=100), department_id: int | None = None, active: bool | None = None,
    page: int = 1, page_size: int = 50, cu: CurrentUser = Depends(require("doctors.view")), db: Session = Depends(get_db),
):
    stmt = select(Doctor).where(Doctor.clinic_id == cu.clinic_id).options(selectinload(Doctor.schedules)).order_by(Doctor.full_name)
    if search:
        like = f"%{search.strip()}%"
        stmt = stmt.where(or_(Doctor.full_name.ilike(like), Doctor.specialization.ilike(like), Doctor.email.ilike(like)))
    if department_id:
        stmt = stmt.where(Doctor.department_id == department_id)
    if active is not None:
        stmt = stmt.where(Doctor.is_active.is_(active))
    rows, total, pages = paginate(db, stmt, page, page_size)
    clinic = cu.clinic
    today = clinic_now(clinic).date()
    ids = [d.id for d in rows]
    today_counts = dict(db.execute(select(Appointment.doctor_id, func.count(Appointment.id)).where(
        Appointment.doctor_id.in_(ids),
        Appointment.starts_at >= datetime.combine(today, time.min),
        Appointment.starts_at <= datetime.combine(today, time.max),
        Appointment.status.notin_(["cancelled", "no_show"])).group_by(Appointment.doctor_id)).all()) if ids else {}
    patient_counts = dict(db.execute(select(Patient.assigned_doctor_id, func.count(Patient.id)).where(
        Patient.assigned_doctor_id.in_(ids), Patient.status == "active").group_by(Patient.assigned_doctor_id)).all()) if ids else {}
    items = [doctor_out(d, {"today_appointments": today_counts.get(d.id, 0), "assigned_patients": patient_counts.get(d.id, 0),
                            "working_today": bool(working_windows(d, today))}) for d in rows]
    return page_of(items, total, page, page_size, pages)


@router.get("/availability")
def availability(day: date | None = None, cu: CurrentUser = Depends(require("doctors.view")), db: Session = Depends(get_db)):
    day = day or clinic_now(cu.clinic).date()
    docs = db.execute(select(Doctor).where(Doctor.clinic_id == cu.clinic_id, Doctor.is_active.is_(True))
                      .options(selectinload(Doctor.schedules)).order_by(Doctor.full_name)).scalars().all()
    out = []
    for d in docs:
        slots = available_slots(db, cu.clinic, d, day)
        free = [s for s in slots if s["available"]]
        out.append({"id": d.id, "full_name": d.full_name, "specialization": d.specialization, "color": d.color,
                    "department_name": d.department.name if d.department else None,
                    "working": bool(working_windows(d, day)),
                    "hours": [f"{a:%H:%M}-{b:%H:%M}" for a, b in working_windows(d, day)],
                    "free_slots": len(free), "total_slots": len(slots), "next_free": free[0]["start"] if free else None})
    return {"date": day.isoformat(), "doctors": out}


@router.post("", status_code=201)
def create_doctor(data: DoctorIn, cu: CurrentUser = Depends(require("doctors.manage")), db: Session = Depends(get_db)):
    enforce_plan_limit(db, cu.clinic_id, "doctors")
    if data.department_id:
        get_scoped(db, Department, data.department_id, cu, "Department")
    if data.invite_user and not data.email:
        raise HTTPException(422, "An email address is required to invite the doctor to sign in.")
    fields = data.model_dump(exclude={"schedules", "invite_user"})
    fields["email"] = (data.email or "").lower()
    d = Doctor(clinic_id=cu.clinic_id, **fields)
    db.add(d)
    _replace_schedule(d, data.schedules if data.schedules is not None else DEFAULT_WEEK)
    db.flush()
    mail = None
    if data.invite_user:
        user, mail = invite_user(db, cu, email=data.email, full_name=data.full_name, role=Role.DOCTOR.value,
                                 phone=data.phone, job_title=data.specialization or "Doctor", department_id=data.department_id)
        d.user_id = user.id
    activity(db, cu, "doctor.created", f"Dr. {d.full_name} added", "doctor", d.id)
    db.commit()
    db.refresh(d)
    return {**doctor_out(d), "invitation": mail}


@router.get("/{doctor_id}")
def get_doctor(doctor_id: int, cu: CurrentUser = Depends(require("doctors.view")), db: Session = Depends(get_db)):
    d = get_scoped(db, Doctor, doctor_id, cu, "Doctor")
    stats = db.execute(select(
        func.count(Appointment.id),
        func.sum(case((Appointment.status == "completed", 1), else_=0)),
        func.sum(case((Appointment.status == "cancelled", 1), else_=0)),
        func.sum(case((Appointment.status == "no_show", 1), else_=0)),
        func.count(func.distinct(Appointment.patient_id)),
    ).where(Appointment.doctor_id == d.id)).one()
    revenue = 0.0
    if cu.has("billing.view"):
        revenue = money(db.scalar(select(func.coalesce(func.sum(Invoice.amount_paid - Invoice.amount_refunded), 0)).where(Invoice.doctor_id == d.id)))
    now = clinic_now(cu.clinic)
    upcoming = db.execute(select(Appointment).where(Appointment.doctor_id == d.id, Appointment.starts_at >= now,
                                                    Appointment.status.in_(["pending", "confirmed"]))
                          .order_by(Appointment.starts_at).limit(10)).scalars().all()
    total, completed, cancelled, no_show, patients = stats
    total = total or 0
    perf = {
        "total_appointments": total, "completed": completed or 0, "cancelled": cancelled or 0, "no_show": no_show or 0,
        "unique_patients": patients or 0, "revenue": revenue,
        "completion_rate": round(100 * (completed or 0) / total, 1) if total else 0,
        "no_show_rate": round(100 * (no_show or 0) / total, 1) if total else 0,
    }
    time_off = [{"id": t.id, "starts_at": t.starts_at, "ends_at": t.ends_at, "reason": t.reason}
                for t in sorted(d.time_off, key=lambda t: t.starts_at) if t.ends_at >= now]
    return doctor_out(d, {
        "performance": perf, "time_off": time_off,
        "upcoming": [{"id": a.id, "starts_at": a.starts_at, "patient_name": a.patient.full_name, "status": a.status,
                      "appointment_type": a.appointment_type} for a in upcoming],
    })


@router.put("/{doctor_id}")
def update_doctor(doctor_id: int, data: DoctorIn, cu: CurrentUser = Depends(require("doctors.manage")), db: Session = Depends(get_db)):
    d = get_scoped(db, Doctor, doctor_id, cu, "Doctor")
    if data.department_id:
        get_scoped(db, Department, data.department_id, cu, "Department")
    if data.is_active and not d.is_active:
        enforce_plan_limit(db, cu.clinic_id, "doctors")
    for k, v in data.model_dump(exclude={"schedules", "invite_user"}).items():
        setattr(d, k, (v or "").lower() if k == "email" else v)
    if data.schedules is not None:
        _replace_schedule(d, data.schedules)
    if d.user_id and (u := db.get(User, d.user_id)):
        u.full_name = d.full_name
        u.department_id = d.department_id
    activity(db, cu, "doctor.updated", f"Dr. {d.full_name} updated", "doctor", d.id)
    db.commit()
    db.refresh(d)
    return doctor_out(d)


@router.put("/{doctor_id}/schedule")
def set_schedule(doctor_id: int, data: ScheduleIn, cu: CurrentUser = Depends(require("doctors.manage")), db: Session = Depends(get_db)):
    d = get_scoped(db, Doctor, doctor_id, cu, "Doctor")
    _replace_schedule(d, data.slots)
    activity(db, cu, "doctor.schedule_updated", f"Schedule updated for Dr. {d.full_name}", "doctor", d.id)
    db.commit()
    db.refresh(d)
    return doctor_out(d)


@router.post("/{doctor_id}/time-off", status_code=201)
def add_time_off(doctor_id: int, data: TimeOffIn, cu: CurrentUser = Depends(require("doctors.manage")), db: Session = Depends(get_db)):
    d = get_scoped(db, Doctor, doctor_id, cu, "Doctor")
    clashes = db.scalar(select(func.count(Appointment.id)).where(
        Appointment.doctor_id == d.id, Appointment.status.in_(["pending", "confirmed"]),
        Appointment.starts_at < data.ends_at, Appointment.ends_at > data.starts_at))
    t = DoctorTimeOff(doctor_id=d.id, starts_at=data.starts_at, ends_at=data.ends_at, reason=data.reason)
    db.add(t)
    activity(db, cu, "doctor.time_off", f"Time off added for Dr. {d.full_name}", "doctor", d.id)
    db.commit()
    return {"id": t.id, "starts_at": t.starts_at, "ends_at": t.ends_at, "reason": t.reason,
            "warning": f"{clashes} existing appointment(s) fall in this period and need rescheduling." if clashes else None}


@router.delete("/{doctor_id}/time-off/{time_off_id}")
def delete_time_off(doctor_id: int, time_off_id: int, cu: CurrentUser = Depends(require("doctors.manage")), db: Session = Depends(get_db)):
    d = get_scoped(db, Doctor, doctor_id, cu, "Doctor")
    t = db.get(DoctorTimeOff, time_off_id)
    if not t or t.doctor_id != d.id:
        raise HTTPException(404, "Time off entry not found.")
    db.delete(t)
    db.commit()
    return {"message": "Time off removed."}


@router.get("/{doctor_id}/slots")
def slots(doctor_id: int, day: date, duration: int | None = Query(None, ge=5, le=480), exclude_appointment_id: int | None = None,
          cu: CurrentUser = Depends(require("appointments.view")), db: Session = Depends(get_db)):
    d = get_scoped(db, Doctor, doctor_id, cu, "Doctor")
    return {"date": day.isoformat(), "doctor_id": d.id, "working_hours": [f"{a:%H:%M}-{b:%H:%M}" for a, b in working_windows(d, day)],
            "slots": available_slots(db, cu.clinic, d, day, duration, exclude_appointment_id)}


@router.get("/{doctor_id}/appointments")
def doctor_appointments(doctor_id: int, page: int = 1, page_size: int = 20, cu: CurrentUser = Depends(require("appointments.view")),
                        db: Session = Depends(get_db)):
    d = get_scoped(db, Doctor, doctor_id, cu, "Doctor")
    stmt = select(Appointment).where(Appointment.doctor_id == d.id).order_by(Appointment.starts_at.desc())
    rows, total, pages = paginate(db, stmt, page, page_size)
    items = [{"id": a.id, "starts_at": a.starts_at, "ends_at": a.ends_at, "status": a.status, "patient_id": a.patient_id,
              "patient_name": a.patient.full_name, "appointment_type": a.appointment_type, "reason": a.reason} for a in rows]
    return page_of(items, total, page, page_size, pages)


@router.get("/{doctor_id}/patients")
def doctor_patients(doctor_id: int, cu: CurrentUser = Depends(require("patients.view")), db: Session = Depends(get_db)):
    d = get_scoped(db, Doctor, doctor_id, cu, "Doctor")
    seen = select(Appointment.patient_id).where(Appointment.doctor_id == d.id)
    rows = db.execute(select(Patient).where(Patient.clinic_id == cu.clinic_id, Patient.status == "active",
                                            or_(Patient.assigned_doctor_id == d.id, Patient.id.in_(seen)))
                      .order_by(Patient.first_name).limit(200)).scalars().all()
    return [{"id": p.id, "patient_code": p.patient_code, "full_name": p.full_name, "phone": p.phone,
             "assigned": p.assigned_doctor_id == d.id} for p in rows]


@router.delete("/{doctor_id}")
def delete_doctor(doctor_id: int, cu: CurrentUser = Depends(require("doctors.manage")), db: Session = Depends(get_db)):
    d = get_scoped(db, Doctor, doctor_id, cu, "Doctor")
    has_history = db.scalar(select(func.count(Appointment.id)).where(Appointment.doctor_id == d.id))
    if has_history:
        d.is_active = False
        activity(db, cu, "doctor.deactivated", f"Dr. {d.full_name} deactivated", "doctor", d.id)
        db.commit()
        return {"message": f"Dr. {d.full_name} has appointment history, so the profile was deactivated instead of deleted."}
    audit(db, cu, "doctor.deleted", "doctor", d.id)
    db.delete(d)
    db.commit()
    return {"message": "Doctor deleted."}
