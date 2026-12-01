"""Patient portal: patient sign-up/sign-in, clinic directory, doctor profiles, online booking and the patient's own
appointments, bills and printable documents.

Security model
- Portal accounts are separate from clinic staff users and carry a token with type "patient"; it is never accepted
  by staff endpoints (and staff tokens are never accepted here).
- A patient only ever sees records linked to their account (`Patient.portal_account_id`). Booking at a clinic creates
  a new clinic patient record for the account; we never attach an account to an existing chart by email/phone,
  because that would expose a clinic's records to anyone who types the same email.
- Only active clinics that keep "listed on the patient portal" switched on appear, and booking also needs
  "online booking" on. Online bookings start as "pending" until the clinic confirms them.
"""
from datetime import date, datetime, time, timedelta

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, status
from fastapi.responses import FileResponse
from pydantic import BaseModel, EmailStr, Field, field_validator
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.database import get_db
from app.core.deps import client_ip
from app.core.ratelimit import rate_limit
from app.core.security import (
    PATIENT_TOKEN_DAYS, create_patient_token, decode_patient_token, hash_password, validate_password_strength, verify_password,
)
from app.models import (
    Appointment, AppointmentEvent, Clinic, Department, Doctor, Invoice, PatientAccount, Patient, Payment, Service,
)
from app.models.base import utcnow
from app.schemas.common import money
from app.services import storage
from app.services.appointments import STATUS_LABELS
from app.services.audit import audit, notify_roles, notify_user
from app.services.clinic import clinic_now, clinic_settings, enforce_plan_limit, method_label, next_patient_code
from app.services.pdf import appointment_slip_pdf, invoice_pdf, receipt_pdf
from app.services.scheduling import WEEKDAYS, available_slots, validate_booking

router = APIRouter(prefix="/portal", tags=["Patient Portal"])

PATIENT_COOKIE = "tcms_patient"
MAX_FAILED_LOGINS = 5
LOCK_MINUTES = 15
MAX_OPEN_ONLINE_BOOKINGS = 3  # per clinic, to stop spam bookings
DAY_KEYS = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]
CANCELLABLE = ("pending", "confirmed")


# ------------------------------------------------------------------------------------------------ schemas
class RegisterIn(BaseModel):
    full_name: str = Field(min_length=2, max_length=200)
    email: EmailStr
    phone: str = Field(min_length=7, max_length=40)
    password: str = Field(min_length=8, max_length=128)
    gender: str = Field(default="", pattern=r"^(|male|female|other)$")
    date_of_birth: date | None = None
    city: str = Field(default="", max_length=120)

    @field_validator("full_name", "phone", "city")
    @classmethod
    def strip(cls, v: str) -> str:
        return v.strip()

    @field_validator("date_of_birth")
    @classmethod
    def dob_past(cls, v: date | None) -> date | None:
        if v and (v > date.today() or v.year < 1900):
            raise ValueError("Enter a valid date of birth.")
        return v


class LoginIn(BaseModel):
    email: EmailStr
    password: str = Field(min_length=1, max_length=128)
    remember: bool = True


class ProfileIn(BaseModel):
    full_name: str = Field(min_length=2, max_length=200)
    phone: str = Field(min_length=7, max_length=40)
    gender: str = Field(default="", pattern=r"^(|male|female|other)$")
    date_of_birth: date | None = None
    city: str = Field(default="", max_length=120)
    address: str = Field(default="", max_length=500)


class PasswordIn(BaseModel):
    current_password: str = Field(min_length=1, max_length=128)
    new_password: str = Field(min_length=8, max_length=128)


class BookIn(BaseModel):
    doctor_id: int
    date: date
    start: str = Field(pattern=r"^\d{2}:\d{2}$")
    reason: str = Field(default="", max_length=500)
    appointment_type: str = Field(default="consultation", pattern=r"^(consultation|follow_up|check_up)$")


class CancelIn(BaseModel):
    reason: str = Field(min_length=3, max_length=300)


# ------------------------------------------------------------------------------------------------ auth helpers
def _token_from(request: Request) -> str | None:
    auth = request.headers.get("authorization", "")
    if auth.lower().startswith("bearer "):
        return auth[7:].strip()
    return request.cookies.get(PATIENT_COOKIE)


def _account_from_request(request: Request, db: Session) -> PatientAccount | None:
    token = _token_from(request)
    payload = decode_patient_token(token) if token else None
    if not payload:
        return None
    acct = db.get(PatientAccount, int(payload["sub"]))
    if not acct or acct.status != "active" or acct.token_version != payload.get("ver"):
        return None
    return acct


def current_patient(request: Request, db: Session = Depends(get_db)) -> PatientAccount:
    acct = _account_from_request(request, db)
    if not acct:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Please sign in to your patient account.",
                            headers={"WWW-Authenticate": "Bearer"})
    return acct


def _set_cookie(response: Response, acct: PatientAccount, remember: bool = True) -> str:
    token = create_patient_token(acct.id, acct.token_version)
    response.set_cookie(PATIENT_COOKIE, token, max_age=PATIENT_TOKEN_DAYS * 86400 if remember else None, path="/",
                        httponly=True, secure=settings.COOKIE_SECURE, samesite="lax")
    return token


def account_out(a: PatientAccount) -> dict:
    return {"id": a.id, "email": a.email, "full_name": a.full_name, "phone": a.phone, "gender": a.gender,
            "date_of_birth": a.date_of_birth, "city": a.city, "address": a.address, "created_at": a.created_at}


# ------------------------------------------------------------------------------------------------ auth endpoints
@router.post("/auth/register", status_code=201, dependencies=[Depends(rate_limit("portal_register", 5, 3600))])
def register(data: RegisterIn, response: Response, db: Session = Depends(get_db)):
    if err := validate_password_strength(data.password):
        raise HTTPException(422, err)
    email = data.email.lower()
    if db.execute(select(PatientAccount.id).where(PatientAccount.email == email)).first():
        raise HTTPException(409, "An account with this email already exists. Sign in instead, or use Forgot password at your clinic.")
    acct = PatientAccount(email=email, password_hash=hash_password(data.password), full_name=data.full_name, phone=data.phone,
                          gender=data.gender, date_of_birth=data.date_of_birth, city=data.city, last_login_at=utcnow())
    db.add(acct)
    db.commit()
    token = _set_cookie(response, acct)
    return {"account": account_out(acct), "access_token": token}


@router.post("/auth/login", dependencies=[Depends(rate_limit("portal_login", 10, 60))])
def login(data: LoginIn, response: Response, db: Session = Depends(get_db)):
    acct = db.execute(select(PatientAccount).where(PatientAccount.email == data.email.lower())).scalar_one_or_none()
    wrong = HTTPException(401, "Incorrect email or password.")
    if not acct:
        verify_password(data.password, "")  # keep timing similar
        raise wrong
    if acct.locked_until and acct.locked_until > utcnow():
        mins = max(1, int((acct.locked_until - utcnow()).total_seconds() // 60) + 1)
        raise HTTPException(423, f"Too many failed attempts. Try again in {mins} minute(s).")
    if not verify_password(data.password, acct.password_hash):
        acct.failed_login_count += 1
        if acct.failed_login_count >= MAX_FAILED_LOGINS:
            acct.locked_until, acct.failed_login_count = utcnow() + timedelta(minutes=LOCK_MINUTES), 0
        db.commit()
        raise wrong
    if acct.status != "active":
        raise HTTPException(403, "This patient account is disabled.")
    acct.failed_login_count, acct.locked_until, acct.last_login_at = 0, None, utcnow()
    db.commit()
    token = _set_cookie(response, acct, data.remember)
    return {"account": account_out(acct), "access_token": token}


@router.post("/auth/logout")
def logout(response: Response):
    response.delete_cookie(PATIENT_COOKIE, path="/")
    return {"ok": True}


@router.get("/auth/session")
def session(request: Request, db: Session = Depends(get_db)):
    """Always 200, so the browser console stays clean for visitors who are not signed in."""
    acct = _account_from_request(request, db)
    return {"authenticated": bool(acct), "account": account_out(acct) if acct else None}


@router.put("/auth/profile")
def update_profile(data: ProfileIn, acct: PatientAccount = Depends(current_patient), db: Session = Depends(get_db)):
    for k, v in data.model_dump().items():
        setattr(acct, k, v.strip() if isinstance(v, str) else v)
    db.commit()
    return account_out(acct)


@router.post("/auth/change-password")
def change_password(data: PasswordIn, response: Response, acct: PatientAccount = Depends(current_patient),
                    db: Session = Depends(get_db)):
    if not verify_password(data.current_password, acct.password_hash):
        raise HTTPException(400, "Your current password is incorrect.")
    if err := validate_password_strength(data.new_password):
        raise HTTPException(422, err)
    acct.password_hash = hash_password(data.new_password)
    acct.token_version += 1  # signs out every other device
    db.commit()
    _set_cookie(response, acct)
    return {"ok": True}


# ------------------------------------------------------------------------------------------------ directory
def _portal_cfg(c: Clinic) -> dict:
    return clinic_settings(c).get("portal", {})


def _listed_clinic(db: Session, slug: str) -> Clinic:
    c = db.execute(select(Clinic).where(Clinic.slug == slug)).scalar_one_or_none()
    if not c or not c.is_active or not _portal_cfg(c).get("listed", True):
        raise HTTPException(404, "Clinic not found.")
    return c


def _hours(c: Clinic) -> list[dict]:
    bh = clinic_settings(c).get("business_hours", {})
    return [{"day": WEEKDAYS[i], "open": bool(bh.get(k, {}).get("open")), "start": bh.get(k, {}).get("start"),
             "end": bh.get(k, {}).get("end")} for i, k in enumerate(DAY_KEYS)]


def _open_now(c: Clinic) -> dict:
    now = clinic_now(c)
    today = _hours(c)[now.weekday()]
    is_open = today["open"] and today["start"] <= now.strftime("%H:%M") < today["end"]
    return {"open_now": bool(is_open), "today": f"{today['start']}–{today['end']}" if today["open"] else "Closed"}


def _logo_url(c: Clinic) -> str | None:
    return f"/api/portal/clinics/{c.slug}/logo" if c.logo_path else None


def _clinic_card(db: Session, c: Clinic) -> dict:
    docs = db.execute(select(Doctor).where(Doctor.clinic_id == c.id, Doctor.is_active.is_(True))).scalars().all()
    depts = db.execute(select(Department.name).where(Department.clinic_id == c.id, Department.is_active.is_(True))
                       .order_by(Department.name)).scalars().all()
    fees = [float(d.consultation_fee or 0) for d in docs if d.consultation_fee]
    cfg = _portal_cfg(c)
    return {
        "slug": c.slug, "name": c.name, "clinic_type": c.clinic_type, "city": c.city, "country": c.country, "address": c.address,
        "phone": c.phone, "email": c.email, "website": c.website, "logo_url": _logo_url(c), "is_demo": c.is_demo,
        "currency": c.currency, "about": cfg.get("about", ""), "online_booking": bool(cfg.get("online_booking", True)),
        "doctors_count": len(docs), "departments": depts,
        "specialties": sorted({d.specialization for d in docs if d.specialization}),
        "fee_min": min(fees) if fees else None, "fee_max": max(fees) if fees else None, **_open_now(c),
    }


@router.get("/clinics")
def list_clinics(q: str | None = Query(None, max_length=100), city: str | None = Query(None, max_length=120),
                 specialty: str | None = Query(None, max_length=120), _: PatientAccount = Depends(current_patient),
                 db: Session = Depends(get_db)):
    clinics = [c for c in db.execute(select(Clinic).where(Clinic.is_active.is_(True)).order_by(Clinic.name)).scalars()
               if _portal_cfg(c).get("listed", True)]
    cards = [_clinic_card(db, c) for c in clinics]
    cities = sorted({c["city"] for c in cards if c["city"]})
    specialties = sorted({s for c in cards for s in c["specialties"]})
    if city:
        cards = [c for c in cards if c["city"].lower() == city.lower()]
    if specialty:
        cards = [c for c in cards if specialty in c["specialties"]]
    if q:
        ql = q.lower()
        cards = [c for c in cards if ql in c["name"].lower() or ql in c["city"].lower() or ql in c["address"].lower()
                 or any(ql in s.lower() for s in c["specialties"] + c["departments"])]
    return {"clinics": cards, "cities": cities, "specialties": specialties}


def _doctor_photo_url(d: Doctor) -> str | None:
    return f"/api/portal/doctors/{d.id}/photo" if d.user and d.user.avatar_path else None


def _doctor_card(d: Doctor) -> dict:
    return {"id": d.id, "full_name": d.full_name, "specialization": d.specialization, "qualifications": d.qualifications,
            "experience_years": d.experience_years, "consultation_fee": money(d.consultation_fee), "gender": d.gender,
            "languages": d.languages, "department": d.department.name if d.department else None, "color": d.color,
            "photo_url": _doctor_photo_url(d),
            "working_days": [WEEKDAYS[w][:3] for w in sorted({s.weekday for s in d.schedules})]}


@router.get("/clinics/{slug}")
def clinic_detail(slug: str, _: PatientAccount = Depends(current_patient), db: Session = Depends(get_db)):
    c = _listed_clinic(db, slug)
    docs = db.execute(select(Doctor).where(Doctor.clinic_id == c.id, Doctor.is_active.is_(True)).order_by(Doctor.full_name)).scalars().all()
    services = db.execute(select(Service).where(Service.clinic_id == c.id, Service.is_active.is_(True))
                          .order_by(Service.name)).scalars().all()
    return {**_clinic_card(db, c), "hours": _hours(c), "doctors": [_doctor_card(d) for d in docs],
            "services": [{"name": s.name, "price": money(s.price), "duration_minutes": s.duration_minutes,
                          "department": s.department.name if s.department else None} for s in services]}


@router.get("/clinics/{slug}/logo")
def clinic_logo(slug: str, db: Session = Depends(get_db)):
    c = _listed_clinic(db, slug)
    if not c.logo_path:
        raise HTTPException(404, "No logo.")
    return FileResponse(storage.resolve(c.logo_path), headers={"Cache-Control": "public, max-age=3600"})


def _portal_doctor(db: Session, doctor_id: int) -> tuple[Doctor, Clinic]:
    d = db.get(Doctor, doctor_id)
    c = db.get(Clinic, d.clinic_id) if d else None
    if not d or not d.is_active or not c or not c.is_active or not _portal_cfg(c).get("listed", True):
        raise HTTPException(404, "Doctor not found.")
    return d, c


@router.get("/doctors/{doctor_id}")
def doctor_profile(doctor_id: int, _: PatientAccount = Depends(current_patient), db: Session = Depends(get_db)):
    d, c = _portal_doctor(db, doctor_id)
    completed = db.scalar(select(func.count()).select_from(Appointment)
                          .where(Appointment.doctor_id == d.id, Appointment.status == "completed")) or 0
    patients = db.scalar(select(func.count(func.distinct(Appointment.patient_id)))
                         .where(Appointment.doctor_id == d.id, Appointment.status == "completed")) or 0
    today = clinic_now(c).date()
    next_slot = None
    for i in range(0, 21):
        day = today + timedelta(days=i)
        free = [s for s in available_slots(db, c, d, day) if s["available"]]
        if free:
            next_slot = {"date": day, "start": free[0]["start"]}
            break
    schedule = [{"day": WEEKDAYS[s.weekday], "weekday": s.weekday, "start": s.start_time.strftime("%H:%M"),
                 "end": s.end_time.strftime("%H:%M")} for s in d.schedules]
    cfg = clinic_settings(c)["appointments"]
    return {**_doctor_card(d), "bio": d.bio, "license_number": d.license_number, "slot_duration": d.slot_duration,
            "schedule": schedule, "stats": {"consultations": completed, "patients": patients}, "next_available": next_slot,
            "max_days_ahead": int(cfg.get("max_days_ahead") or 90),
            "clinic": {k: v for k, v in _clinic_card(db, c).items() if k not in ("departments",)}}


@router.get("/doctors/{doctor_id}/photo")
def doctor_photo(doctor_id: int, db: Session = Depends(get_db)):
    d, _ = _portal_doctor(db, doctor_id)
    if not d.user or not d.user.avatar_path:
        raise HTTPException(404, "No photo.")
    return FileResponse(storage.resolve(d.user.avatar_path), headers={"Cache-Control": "public, max-age=3600"})


@router.get("/doctors/{doctor_id}/slots")
def doctor_slots(doctor_id: int, day: date, _: PatientAccount = Depends(current_patient), db: Session = Depends(get_db)):
    d, c = _portal_doctor(db, doctor_id)
    today = clinic_now(c).date()
    max_days = int(clinic_settings(c)["appointments"].get("max_days_ahead") or 90)
    if day < today or day > today + timedelta(days=max_days):
        return {"date": day, "slots": [], "working": False}
    slots = available_slots(db, c, d, day)
    return {"date": day, "working": bool(slots), "slots": [{"start": s["start"], "end": s["end"], "available": s["available"]}
                                                          for s in slots]}


# ------------------------------------------------------------------------------------------------ bookings
def _my_patient_ids(acct: PatientAccount):
    return select(Patient.id).where(Patient.portal_account_id == acct.id)


def _appt_out(a: Appointment, now_by_clinic: dict[int, datetime]) -> dict:
    now = now_by_clinic.get(a.clinic_id)
    return {
        "id": a.id, "reference": f"APT-{a.id:06d}", "status": a.status, "status_label": STATUS_LABELS.get(a.status, a.status),
        "starts_at": a.starts_at, "ends_at": a.ends_at, "appointment_type": a.appointment_type, "reason": a.reason,
        "cancellation_reason": a.cancellation_reason, "queue_number": a.queue_number, "source": a.source,
        "doctor": {"id": a.doctor.id, "full_name": a.doctor.full_name, "specialization": a.doctor.specialization,
                   "photo_url": _doctor_photo_url(a.doctor), "color": a.doctor.color,
                   "consultation_fee": money(a.doctor.consultation_fee)},
        "department": a.department.name if a.department else None,
        "clinic_id": a.clinic_id,
        "can_cancel": a.status in CANCELLABLE and now is not None and a.starts_at > now,
        "upcoming": now is not None and a.starts_at >= now and a.status not in ("cancelled", "no_show", "completed"),
        "created_at": a.created_at,
    }


def _clinic_brief(c: Clinic) -> dict:
    return {"slug": c.slug, "name": c.name, "city": c.city, "address": c.address, "phone": c.phone, "currency": c.currency,
            "logo_url": _logo_url(c), "is_demo": c.is_demo}


def _serialize(db: Session, appts: list[Appointment]) -> list[dict]:
    clinics = {cid: db.get(Clinic, cid) for cid in {a.clinic_id for a in appts}}
    now = {cid: clinic_now(c) for cid, c in clinics.items()}
    out = []
    for a in appts:
        row = _appt_out(a, now)
        row["clinic"] = _clinic_brief(clinics[a.clinic_id])
        out.append(row)
    return out


@router.post("/appointments", status_code=201, dependencies=[Depends(rate_limit("portal_book", 10, 3600))])
def book(data: BookIn, request: Request, acct: PatientAccount = Depends(current_patient), db: Session = Depends(get_db)):
    d, c = _portal_doctor(db, data.doctor_id)
    if not _portal_cfg(c).get("online_booking", True):
        raise HTTPException(409, f"{c.name} does not take online bookings right now. Please call {c.phone or 'the clinic'}.")
    try:
        start = datetime.combine(data.date, time.fromisoformat(data.start))
    except ValueError as exc:
        raise HTTPException(422, "Invalid time.") from exc
    patient = db.execute(select(Patient).where(Patient.clinic_id == c.id, Patient.portal_account_id == acct.id)
                         .order_by(Patient.id)).scalars().first()
    if patient:
        open_count = db.scalar(select(func.count()).select_from(Appointment).where(
            Appointment.patient_id == patient.id, Appointment.source == "portal", Appointment.status.in_(CANCELLABLE),
            Appointment.starts_at >= clinic_now(c))) or 0
        if open_count >= MAX_OPEN_ONLINE_BOOKINGS:
            raise HTTPException(409, f"You already have {open_count} upcoming online bookings at {c.name}. "
                                     "Cancel one or wait for your visit before booking another.")
    duration = d.slot_duration or int(clinic_settings(c)["appointments"]["default_duration"])
    # Raises a clear 409/422 for past times, outside working hours, time off or double booking.
    end = validate_booking(db, c, d, patient.id if patient else 0, start, duration)
    if not patient:
        try:
            enforce_plan_limit(db, c.id, "patients")
        except HTTPException as exc:
            raise HTTPException(409, f"{c.name} is not accepting new online patients right now. "
                                     f"Please call {c.phone or 'the clinic'}.") from exc
        first, _, last = acct.full_name.partition(" ")
        patient = Patient(clinic_id=c.id, patient_code=next_patient_code(db, c.id), first_name=first, last_name=last,
                          date_of_birth=acct.date_of_birth, gender=acct.gender, phone=acct.phone, email=acct.email,
                          address=acct.address, city=acct.city, portal_account_id=acct.id)
        db.add(patient)
        db.flush()
    consult = db.execute(select(Service).where(Service.clinic_id == c.id, Service.department_id == d.department_id,
                                               Service.is_consultation.is_(True))).scalars().first() if d.department_id else None
    a = Appointment(clinic_id=c.id, patient_id=patient.id, doctor_id=d.id, department_id=d.department_id,
                    service_id=consult.id if consult else None, starts_at=start, ends_at=end, duration_minutes=duration,
                    appointment_type=data.appointment_type, status="pending", reason=data.reason.strip(), source="portal")
    a.history.append(AppointmentEvent(event="created", to_status="pending",
                                      details=f"Booked online by the patient for {start:%d %b %Y %H:%M}"))
    db.add(a)
    db.flush()
    title = f"New online booking: {patient.full_name}"
    body = f"{d.full_name} · {start:%a %d %b, %I:%M %p} · please confirm"
    notify_roles(db, c.id, ["owner", "admin", "receptionist"], title, body, "appointment", "/appointments")
    if d.user_id:
        notify_user(db, c.id, d.user_id, title, body, "appointment", "/appointments")
    audit(db, None, "portal.appointment_booked", "appointment", a.id, {"doctor_id": d.id}, clinic_id=c.id,
          ip=client_ip(request), user_agent=request.headers.get("user-agent", "")[:400])
    db.commit()
    db.refresh(a)
    return _serialize(db, [a])[0]


@router.get("/appointments")
def my_appointments(acct: PatientAccount = Depends(current_patient), db: Session = Depends(get_db)):
    appts = db.execute(select(Appointment).where(Appointment.patient_id.in_(_my_patient_ids(acct)))
                       .order_by(Appointment.starts_at.desc()).limit(300)).scalars().all()
    rows = _serialize(db, appts)
    upcoming = sorted([r for r in rows if r["upcoming"]], key=lambda r: r["starts_at"])
    past = [r for r in rows if not r["upcoming"]]
    return {"upcoming": upcoming, "past": past}


def _my_appointment(db: Session, acct: PatientAccount, appt_id: int) -> Appointment:
    a = db.execute(select(Appointment).where(Appointment.id == appt_id,
                                             Appointment.patient_id.in_(_my_patient_ids(acct)))).scalar_one_or_none()
    if not a:
        raise HTTPException(404, "Appointment not found.")
    return a


@router.post("/appointments/{appt_id}/cancel")
def cancel(appt_id: int, data: CancelIn, request: Request, acct: PatientAccount = Depends(current_patient),
           db: Session = Depends(get_db)):
    a = _my_appointment(db, acct, appt_id)
    c = db.get(Clinic, a.clinic_id)
    if a.status not in CANCELLABLE or a.starts_at <= clinic_now(c):
        raise HTTPException(409, "This appointment can no longer be cancelled online. Please contact the clinic.")
    old = a.status
    a.status, a.cancellation_reason = "cancelled", data.reason.strip()
    a.history.append(AppointmentEvent(event="status_changed", from_status=old, to_status="cancelled",
                                      details=f"Cancelled by the patient online: {data.reason.strip()}"[:500]))
    notify_roles(db, c.id, ["owner", "admin", "receptionist"], f"Online booking cancelled: {a.patient.full_name}",
                 f"{a.doctor.full_name} · {a.starts_at:%a %d %b, %I:%M %p}", "appointment", "/appointments")
    audit(db, None, "portal.appointment_cancelled", "appointment", a.id, clinic_id=c.id, ip=client_ip(request))
    db.commit()
    return _serialize(db, [a])[0]


def _pdf(data: bytes, filename: str) -> Response:
    return Response(data, media_type="application/pdf",
                    headers={"Content-Disposition": f'inline; filename="{filename}"', "Cache-Control": "no-store"})


@router.get("/appointments/{appt_id}/slip")
def appointment_slip(appt_id: int, acct: PatientAccount = Depends(current_patient), db: Session = Depends(get_db)):
    a = _my_appointment(db, acct, appt_id)
    return _pdf(appointment_slip_pdf(db.get(Clinic, a.clinic_id), a), f"appointment-APT-{a.id:06d}.pdf")


# ------------------------------------------------------------------------------------------------ bills
@router.get("/invoices")
def my_invoices(acct: PatientAccount = Depends(current_patient), db: Session = Depends(get_db)):
    invs = db.execute(select(Invoice).where(Invoice.patient_id.in_(_my_patient_ids(acct)), Invoice.status != "draft")
                      .order_by(Invoice.issue_date.desc(), Invoice.id.desc()).limit(300)).scalars().all()
    clinics = {cid: db.get(Clinic, cid) for cid in {i.clinic_id for i in invs}}
    out = []
    for i in invs:
        c = clinics[i.clinic_id]
        out.append({
            "id": i.id, "invoice_number": i.invoice_number, "issue_date": i.issue_date, "due_date": i.due_date, "status": i.status,
            "total": money(i.total), "amount_paid": money(i.amount_paid), "balance": money(i.balance), "currency": c.currency,
            "doctor": i.doctor.full_name if i.doctor else None, "clinic": _clinic_brief(c),
            "items": [{"description": it.description, "quantity": float(it.quantity), "amount": money(it.amount)} for it in i.items],
            "payments": [{"id": p.id, "receipt_number": f"R-{p.id:06d}", "kind": p.kind, "amount": money(p.amount),
                          "method": method_label(p.method), "paid_at": p.paid_at} for p in i.payments],
        })
    due = sum(x["balance"] for x in out if x["status"] not in ("void", "refunded"))
    return {"invoices": out, "total_due": round(due, 2)}


@router.get("/invoices/{invoice_id}/pdf")
def my_invoice_pdf(invoice_id: int, acct: PatientAccount = Depends(current_patient), db: Session = Depends(get_db)):
    inv = db.execute(select(Invoice).where(Invoice.id == invoice_id, Invoice.status != "draft",
                                           Invoice.patient_id.in_(_my_patient_ids(acct)))).scalar_one_or_none()
    if not inv:
        raise HTTPException(404, "Invoice not found.")
    return _pdf(invoice_pdf(db.get(Clinic, inv.clinic_id), inv), f"{inv.invoice_number}.pdf")


@router.get("/payments/{payment_id}/receipt")
def my_receipt(payment_id: int, acct: PatientAccount = Depends(current_patient), db: Session = Depends(get_db)):
    pay = db.execute(select(Payment).join(Invoice, Payment.invoice_id == Invoice.id)
                     .where(Payment.id == payment_id, Invoice.patient_id.in_(_my_patient_ids(acct)))).scalar_one_or_none()
    if not pay:
        raise HTTPException(404, "Receipt not found.")
    return _pdf(receipt_pdf(db.get(Clinic, pay.clinic_id), pay), f"receipt-R-{pay.id:06d}.pdf")


__all__ = ["router", "PATIENT_COOKIE"]
