"""Appointment scheduling rules: working hours, time off, and double-booking prevention."""
from datetime import date, datetime, time, timedelta

from fastapi import HTTPException, status
from sqlalchemy import and_, select
from sqlalchemy.orm import Session

from app.models import Appointment, Clinic, Doctor, DoctorTimeOff
from app.services.clinic import clinic_now, clinic_settings

BLOCKING_STATUSES = ("pending", "confirmed", "checked_in", "in_progress", "completed")
WEEKDAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]


def working_windows(doctor: Doctor, day: date) -> list[tuple[datetime, datetime]]:
    wd = day.weekday()
    return sorted(
        (datetime.combine(day, s.start_time), datetime.combine(day, s.end_time))
        for s in doctor.schedules if s.weekday == wd and s.end_time > s.start_time
    )


def within_schedule(doctor: Doctor, start: datetime, end: datetime) -> bool:
    return any(ws <= start and end <= we for ws, we in working_windows(doctor, start.date()))


def time_off_overlap(db: Session, doctor_id: int, start: datetime, end: datetime) -> DoctorTimeOff | None:
    return db.execute(select(DoctorTimeOff).where(
        DoctorTimeOff.doctor_id == doctor_id, DoctorTimeOff.starts_at < end, DoctorTimeOff.ends_at > start)).scalars().first()


def find_conflict(db: Session, doctor_id: int, start: datetime, end: datetime, exclude_id: int | None = None,
                  buffer_minutes: int = 0) -> Appointment | None:
    s, e = start - timedelta(minutes=buffer_minutes), end + timedelta(minutes=buffer_minutes)
    stmt = select(Appointment).where(
        Appointment.doctor_id == doctor_id, Appointment.status.in_(BLOCKING_STATUSES),
        Appointment.appointment_type != "walk_in",
        and_(Appointment.starts_at < e, Appointment.ends_at > s),
    )
    if exclude_id:
        stmt = stmt.where(Appointment.id != exclude_id)
    return db.execute(stmt.order_by(Appointment.starts_at)).scalars().first()


def find_patient_conflict(db: Session, patient_id: int, start: datetime, end: datetime, exclude_id: int | None = None) -> Appointment | None:
    stmt = select(Appointment).where(
        Appointment.patient_id == patient_id, Appointment.status.in_(("pending", "confirmed", "checked_in", "in_progress")),
        and_(Appointment.starts_at < end, Appointment.ends_at > start))
    if exclude_id:
        stmt = stmt.where(Appointment.id != exclude_id)
    return db.execute(stmt).scalars().first()


def validate_booking(db: Session, clinic: Clinic, doctor: Doctor, patient_id: int, start: datetime, duration: int,
                     exclude_id: int | None = None, check_past: bool = True) -> datetime:
    """Raise a descriptive 409/422 if the slot cannot be booked. Returns the computed end time."""
    if not doctor.is_active:
        raise HTTPException(status.HTTP_409_CONFLICT, f"{doctor.full_name} is inactive and cannot take appointments.")
    cfg = clinic_settings(clinic)["appointments"]
    end = start + timedelta(minutes=duration)
    now = clinic_now(clinic)
    if check_past and start < now - timedelta(minutes=5):
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "The appointment time is in the past. Choose a future date and time.")
    max_days = int(cfg.get("max_days_ahead") or 365)
    if start > now + timedelta(days=max_days):
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, f"Appointments can be booked at most {max_days} days ahead.")
    if not within_schedule(doctor, start, end):
        windows = working_windows(doctor, start.date())
        hours = ", ".join(f"{a:%H:%M}–{b:%H:%M}" for a, b in windows) or "not working"
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            f"{doctor.full_name} is not available at that time. Working hours on {WEEKDAYS[start.weekday()]}: {hours}.",
        )
    off = time_off_overlap(db, doctor.id, start, end)
    if off:
        raise HTTPException(status.HTTP_409_CONFLICT,
                            f"{doctor.full_name} is unavailable ({off.reason or 'time off'}) from {off.starts_at:%d %b %H:%M} to {off.ends_at:%d %b %H:%M}.")
    if not cfg.get("allow_overlap"):
        c = find_conflict(db, doctor.id, start, end, exclude_id, int(cfg.get("buffer_minutes") or 0))
        if c:
            raise HTTPException(
                status.HTTP_409_CONFLICT,
                f"Double booking prevented: {doctor.full_name} already has an appointment from "
                f"{c.starts_at:%H:%M} to {c.ends_at:%H:%M} on {c.starts_at:%d %b %Y}. Pick another time slot.",
            )
    pc = find_patient_conflict(db, patient_id, start, end, exclude_id)
    if pc:
        raise HTTPException(status.HTTP_409_CONFLICT,
                            f"This patient already has an appointment at {pc.starts_at:%H:%M} on {pc.starts_at:%d %b %Y}.")
    return end


def available_slots(db: Session, clinic: Clinic, doctor: Doctor, day: date, duration: int | None = None,
                    exclude_id: int | None = None) -> list[dict]:
    cfg = clinic_settings(clinic)["appointments"]
    duration = duration or doctor.slot_duration or int(cfg["default_duration"])
    step = int(cfg.get("slot_interval") or 15)
    buffer = int(cfg.get("buffer_minutes") or 0)
    now = clinic_now(clinic)
    day_start, day_end = datetime.combine(day, time.min), datetime.combine(day, time.max)
    booked = db.execute(select(Appointment).where(
        Appointment.doctor_id == doctor.id, Appointment.status.in_(BLOCKING_STATUSES),
        Appointment.appointment_type != "walk_in",
        Appointment.starts_at < day_end, Appointment.ends_at > day_start)).scalars().all()
    if exclude_id:
        booked = [b for b in booked if b.id != exclude_id]
    offs = db.execute(select(DoctorTimeOff).where(DoctorTimeOff.doctor_id == doctor.id,
                                                  DoctorTimeOff.starts_at < day_end, DoctorTimeOff.ends_at > day_start)).scalars().all()
    slots = []
    for ws, we in working_windows(doctor, day):
        t = ws
        while t + timedelta(minutes=duration) <= we:
            end = t + timedelta(minutes=duration)
            reason = None
            if t < now:
                reason = "past"
            elif any(o.starts_at < end and o.ends_at > t for o in offs):
                reason = "time_off"
            elif not cfg.get("allow_overlap") and any(
                b.starts_at < end + timedelta(minutes=buffer) and b.ends_at > t - timedelta(minutes=buffer) for b in booked
            ):
                reason = "booked"
            slots.append({"start": t.strftime("%H:%M"), "end": end.strftime("%H:%M"), "available": reason is None, "reason": reason})
            t += timedelta(minutes=step)
    return slots
