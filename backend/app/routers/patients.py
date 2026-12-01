"""Patient management: registration, profile, history, notes and documents."""
from datetime import date

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, UploadFile
from fastapi.responses import FileResponse
from pydantic import BaseModel, EmailStr, Field, field_validator
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.deps import CurrentUser, get_scoped, require
from app.models import (
    Appointment, Doctor, Invoice, MedicalRecord, Patient, PatientDocument, PatientNote, Payment,
)
from app.schemas.common import money, page_of, paginate
from app.services import storage
from app.services.audit import activity, audit
from app.services.clinic import clinic_now, enforce_plan_limit, next_patient_code

router = APIRouter(prefix="/patients", tags=["Patients"])

GENDERS = {"male", "female", "other", "unspecified", ""}
BLOOD_GROUPS = {"", "A+", "A-", "B+", "B-", "AB+", "AB-", "O+", "O-"}
PHONE_RE = r"^[+0-9()\-\s]{5,40}$"
CLINICAL_CATEGORIES = {"lab", "imaging", "prescription", "clinical"}
DOC_CATEGORIES = {"general", "identity", "insurance"} | CLINICAL_CATEGORIES


class PatientIn(BaseModel):
    first_name: str = Field(min_length=1, max_length=100)
    last_name: str = Field(default="", max_length=100)
    date_of_birth: date | None = None
    gender: str = ""
    phone: str = Field(pattern=PHONE_RE)
    email: EmailStr | None = None
    address: str = Field(default="", max_length=1000)
    city: str = Field(default="", max_length=120)
    blood_group: str = ""
    emergency_contact_name: str = Field(default="", max_length=200)
    emergency_contact_phone: str = Field(default="", max_length=40)
    emergency_contact_relation: str = Field(default="", max_length=60)
    assigned_doctor_id: int | None = None
    allergies: str | None = Field(default=None, max_length=2000)
    chronic_conditions: str | None = Field(default=None, max_length=2000)
    communication_opt_in: bool = True
    allow_duplicate: bool = False

    @field_validator("first_name", "last_name", "phone", "city", mode="before")
    @classmethod
    def _strip(cls, v):
        return v.strip() if isinstance(v, str) else v

    @field_validator("gender")
    @classmethod
    def _gender(cls, v: str) -> str:
        v = (v or "").lower()
        if v not in GENDERS:
            raise ValueError("Gender must be male, female, other or unspecified")
        return v

    @field_validator("blood_group")
    @classmethod
    def _bg(cls, v: str) -> str:
        v = (v or "").upper()
        if v not in BLOOD_GROUPS:
            raise ValueError("Invalid blood group")
        return v

    @field_validator("date_of_birth")
    @classmethod
    def _dob(cls, v: date | None) -> date | None:
        if v and v > date.today():
            raise ValueError("Date of birth cannot be in the future")
        if v and v.year < 1900:
            raise ValueError("Date of birth looks incorrect")
        return v

    @field_validator("emergency_contact_phone")
    @classmethod
    def _ephone(cls, v: str) -> str:
        import re
        if v and not re.match(PHONE_RE, v):
            raise ValueError("Emergency contact phone is not a valid phone number")
        return v


class NoteIn(BaseModel):
    body: str = Field(min_length=1, max_length=5000)


def age(dob: date | None) -> int | None:
    if not dob:
        return None
    t = date.today()
    return t.year - dob.year - ((t.month, t.day) < (dob.month, dob.day))


def patient_out(p: Patient, cu: CurrentUser, extra: dict | None = None) -> dict:
    out = {
        "id": p.id, "patient_code": p.patient_code, "first_name": p.first_name, "last_name": p.last_name,
        "full_name": p.full_name, "date_of_birth": p.date_of_birth, "age": age(p.date_of_birth), "gender": p.gender,
        "phone": p.phone, "email": p.email, "address": p.address, "city": p.city, "blood_group": p.blood_group,
        "emergency_contact_name": p.emergency_contact_name, "emergency_contact_phone": p.emergency_contact_phone,
        "emergency_contact_relation": p.emergency_contact_relation, "assigned_doctor_id": p.assigned_doctor_id,
        "assigned_doctor_name": p.assigned_doctor.full_name if p.assigned_doctor else None,
        "registered_at": p.registered_at, "status": p.status, "is_walk_in": p.is_walk_in,
        "communication_opt_in": p.communication_opt_in, "created_at": p.created_at,
    }
    # Clinical summary fields are only returned to clinically authorised staff.
    if cu.has("medical_records.view"):
        out["allergies"] = p.allergies
        out["chronic_conditions"] = p.chronic_conditions
    if extra:
        out.update(extra)
    return out


def _check_doctor(db: Session, cu: CurrentUser, doctor_id: int | None) -> None:
    if doctor_id:
        get_scoped(db, Doctor, doctor_id, cu, "Doctor")


def create_patient_record(db: Session, cu: CurrentUser, data: PatientIn, walk_in: bool = False) -> Patient:
    enforce_plan_limit(db, cu.clinic_id, "patients")
    _check_doctor(db, cu, data.assigned_doctor_id)
    if not data.allow_duplicate:
        dup = db.execute(select(Patient).where(
            Patient.clinic_id == cu.clinic_id, Patient.phone == data.phone,
            func.lower(Patient.first_name) == data.first_name.lower())).scalars().first()
        if dup:
            raise HTTPException(409, f"A patient named {dup.full_name} with this phone number already exists ({dup.patient_code}). "
                                     "Open the existing record, or confirm to create a separate patient.")
    fields = data.model_dump(exclude={"allow_duplicate", "allergies", "chronic_conditions"})
    fields["email"] = (data.email or "").lower()
    p = Patient(clinic_id=cu.clinic_id, patient_code=next_patient_code(db, cu.clinic_id), is_walk_in=walk_in,
                registered_at=clinic_now(cu.clinic).date(), **fields)
    if cu.has("medical_records.edit"):
        p.allergies = data.allergies or ""
        p.chronic_conditions = data.chronic_conditions or ""
    db.add(p)
    db.flush()
    activity(db, cu, "patient.added", f"Patient {p.full_name} ({p.patient_code}) registered", "patient", p.id)
    return p


@router.get("")
def list_patients(
    search: str | None = Query(None, max_length=100), status: str = Query("active", pattern="^(active|archived|all)$"),
    gender: str | None = None, doctor_id: int | None = None, blood_group: str | None = None,
    registered_from: date | None = None, registered_to: date | None = None,
    sort: str = Query("created_at", pattern="^(created_at|first_name|patient_code|registered_at|date_of_birth)$"),
    order: str = Query("desc", pattern="^(asc|desc)$"), page: int = 1, page_size: int = 20,
    cu: CurrentUser = Depends(require("patients.view")), db: Session = Depends(get_db),
):
    stmt = select(Patient).where(Patient.clinic_id == cu.clinic_id)
    if status != "all":
        stmt = stmt.where(Patient.status == status)
    if search:
        s = search.strip()
        like = f"%{s}%"
        conds = [Patient.first_name.ilike(like), Patient.last_name.ilike(like), Patient.phone.ilike(like),
                 Patient.email.ilike(like), Patient.patient_code.ilike(like),
                 (Patient.first_name + " " + Patient.last_name).ilike(like)]
        stmt = stmt.where(or_(*conds))
    if gender:
        stmt = stmt.where(Patient.gender == gender)
    if doctor_id:
        stmt = stmt.where(Patient.assigned_doctor_id == doctor_id)
    if blood_group:
        stmt = stmt.where(Patient.blood_group == blood_group)
    if registered_from:
        stmt = stmt.where(Patient.registered_at >= registered_from)
    if registered_to:
        stmt = stmt.where(Patient.registered_at <= registered_to)
    col = getattr(Patient, sort)
    stmt = stmt.order_by(col.asc() if order == "asc" else col.desc(), Patient.id.desc())
    rows, total, pages = paginate(db, stmt, page, page_size)
    ids = [p.id for p in rows]
    last_visits = dict(db.execute(select(Appointment.patient_id, func.max(Appointment.starts_at)).where(
        Appointment.patient_id.in_(ids), Appointment.status == "completed").group_by(Appointment.patient_id)).all()) if ids else {}
    return page_of([patient_out(p, cu, {"last_visit": last_visits.get(p.id)}) for p in rows], total, page, page_size, pages)


@router.post("", status_code=201)
def create_patient(data: PatientIn, cu: CurrentUser = Depends(require("patients.create")), db: Session = Depends(get_db)):
    p = create_patient_record(db, cu, data)
    db.commit()
    db.refresh(p)
    return patient_out(p, cu)


@router.get("/{patient_id}")
def get_patient(patient_id: int, cu: CurrentUser = Depends(require("patients.view")), db: Session = Depends(get_db)):
    p = get_scoped(db, Patient, patient_id, cu, "Patient")
    stats = db.execute(select(func.count(Appointment.id), func.max(Appointment.starts_at)).where(
        Appointment.patient_id == p.id, Appointment.status == "completed")).one()
    now = clinic_now(cu.clinic)
    upcoming = db.execute(select(Appointment).where(Appointment.patient_id == p.id, Appointment.starts_at >= now,
                                                    Appointment.status.in_(["pending", "confirmed"]))
                          .order_by(Appointment.starts_at).limit(1)).scalar_one_or_none()
    extra = {"visit_count": stats[0] or 0, "last_visit": stats[1],
             "next_appointment": {"id": upcoming.id, "starts_at": upcoming.starts_at, "doctor_name": upcoming.doctor.full_name}
             if upcoming else None}
    if cu.has("billing.view"):
        extra["outstanding_balance"] = money(db.scalar(select(func.coalesce(func.sum(Invoice.balance), 0)).where(
            Invoice.patient_id == p.id, Invoice.status.in_(["unpaid", "partially_paid"]))))
    audit(db, cu, "patient.viewed", "patient", p.id)
    db.commit()
    return patient_out(p, cu, extra)


@router.put("/{patient_id}")
def update_patient(patient_id: int, data: PatientIn, cu: CurrentUser = Depends(require("patients.edit")), db: Session = Depends(get_db)):
    p = get_scoped(db, Patient, patient_id, cu, "Patient")
    _check_doctor(db, cu, data.assigned_doctor_id)
    for k, v in data.model_dump(exclude={"allow_duplicate", "allergies", "chronic_conditions"}).items():
        setattr(p, k, (v or "").lower() if k == "email" else v)
    if cu.has("medical_records.edit"):
        if data.allergies is not None:
            p.allergies = data.allergies
        if data.chronic_conditions is not None:
            p.chronic_conditions = data.chronic_conditions
    audit(db, cu, "patient.updated", "patient", p.id)
    activity(db, cu, "patient.updated", f"Patient {p.full_name} updated", "patient", p.id)
    db.commit()
    db.refresh(p)
    return patient_out(p, cu)


@router.post("/{patient_id}/archive")
def archive_patient(patient_id: int, cu: CurrentUser = Depends(require("patients.delete")), db: Session = Depends(get_db)):
    p = get_scoped(db, Patient, patient_id, cu, "Patient")
    p.status = "archived"
    audit(db, cu, "patient.archived", "patient", p.id)
    activity(db, cu, "patient.archived", f"Patient {p.full_name} archived", "patient", p.id)
    db.commit()
    return patient_out(p, cu)


@router.post("/{patient_id}/restore")
def restore_patient(patient_id: int, cu: CurrentUser = Depends(require("patients.delete")), db: Session = Depends(get_db)):
    p = get_scoped(db, Patient, patient_id, cu, "Patient")
    enforce_plan_limit(db, cu.clinic_id, "patients")
    p.status = "active"
    audit(db, cu, "patient.restored", "patient", p.id)
    db.commit()
    return patient_out(p, cu)


@router.delete("/{patient_id}")
def delete_patient(patient_id: int, cu: CurrentUser = Depends(require("patients.delete")), db: Session = Depends(get_db)):
    p = get_scoped(db, Patient, patient_id, cu, "Patient")
    linked = (db.scalar(select(func.count(Appointment.id)).where(Appointment.patient_id == p.id)) or 0) + \
             (db.scalar(select(func.count(Invoice.id)).where(Invoice.patient_id == p.id)) or 0) + \
             (db.scalar(select(func.count(MedicalRecord.id)).where(MedicalRecord.patient_id == p.id)) or 0)
    if linked:
        raise HTTPException(409, "This patient has appointments, invoices or medical records. Archive the patient instead "
                                 "so the history is preserved.")
    for d in db.execute(select(PatientDocument).where(PatientDocument.patient_id == p.id)).scalars():
        storage.delete(d.stored_path)
    audit(db, cu, "patient.deleted", "patient", p.id, {"patient_code": p.patient_code})
    db.delete(p)
    db.commit()
    return {"message": "Patient permanently deleted."}


# ---------------------------------------------------------------- history

@router.get("/{patient_id}/appointments")
def patient_appointments(patient_id: int, cu: CurrentUser = Depends(require("appointments.view")), db: Session = Depends(get_db)):
    p = get_scoped(db, Patient, patient_id, cu, "Patient")
    rows = db.execute(select(Appointment).where(Appointment.patient_id == p.id).order_by(Appointment.starts_at.desc())).scalars()
    return [{"id": a.id, "starts_at": a.starts_at, "ends_at": a.ends_at, "status": a.status, "doctor_id": a.doctor_id,
             "doctor_name": a.doctor.full_name, "appointment_type": a.appointment_type, "reason": a.reason,
             "department_name": a.department.name if a.department else None} for a in rows]


@router.get("/{patient_id}/payments")
def patient_payments(patient_id: int, cu: CurrentUser = Depends(require("billing.view")), db: Session = Depends(get_db)):
    p = get_scoped(db, Patient, patient_id, cu, "Patient")
    invoices = db.execute(select(Invoice).where(Invoice.patient_id == p.id).order_by(Invoice.issue_date.desc())).scalars().all()
    payments = db.execute(select(Payment).join(Invoice).where(Invoice.patient_id == p.id).order_by(Payment.paid_at.desc())).scalars().all()
    return {
        "invoices": [{"id": i.id, "invoice_number": i.invoice_number, "issue_date": i.issue_date, "status": i.status,
                      "total": money(i.total), "amount_paid": money(i.amount_paid), "balance": money(i.balance)} for i in invoices],
        "payments": [{"id": x.id, "invoice_id": x.invoice_id, "invoice_number": x.invoice.invoice_number, "kind": x.kind,
                      "amount": money(x.amount), "method": x.method, "paid_at": x.paid_at, "reference": x.reference} for x in payments],
        "summary": {"total_billed": money(sum(float(i.total) for i in invoices if i.status != "void")),
                    "total_paid": money(sum(float(i.amount_paid) - float(i.amount_refunded) for i in invoices)),
                    "outstanding": money(sum(float(i.balance) for i in invoices if i.status in ("unpaid", "partially_paid")))},
    }


@router.get("/{patient_id}/timeline")
def patient_timeline(patient_id: int, cu: CurrentUser = Depends(require("patients.view")), db: Session = Depends(get_db)):
    p = get_scoped(db, Patient, patient_id, cu, "Patient")
    events: list[dict] = [{"type": "registered", "at": p.created_at, "title": "Patient registered", "detail": p.patient_code}]
    if cu.has("appointments.view"):
        for a in db.execute(select(Appointment).where(Appointment.patient_id == p.id)).scalars():
            events.append({"type": "appointment", "at": a.starts_at, "title": f"{a.appointment_type.replace('_', ' ').title()} with {a.doctor.full_name}",
                           "detail": a.status.replace("_", " "), "id": a.id})
    if cu.has("medical_records.view"):
        for r in db.execute(select(MedicalRecord).where(MedicalRecord.patient_id == p.id)).scalars():
            events.append({"type": "medical_record", "at": r.created_at, "title": r.title, "detail": r.record_type.replace("_", " "), "id": r.id})
    if cu.has("billing.view"):
        for i in db.execute(select(Invoice).where(Invoice.patient_id == p.id)).scalars():
            events.append({"type": "invoice", "at": i.created_at, "title": f"Invoice {i.invoice_number}",
                           "detail": f"{i.status.replace('_', ' ')} · {money(i.total):,.2f}", "id": i.id})
    for n in db.execute(select(PatientNote).where(PatientNote.patient_id == p.id)).scalars():
        events.append({"type": "note", "at": n.created_at, "title": "Note added", "detail": n.body[:120], "id": n.id})
    events.sort(key=lambda e: e["at"], reverse=True)
    return events


# ---------------------------------------------------------------- notes

@router.get("/{patient_id}/notes")
def list_notes(patient_id: int, cu: CurrentUser = Depends(require("patients.view")), db: Session = Depends(get_db)):
    p = get_scoped(db, Patient, patient_id, cu, "Patient")
    rows = db.execute(select(PatientNote).where(PatientNote.patient_id == p.id).order_by(PatientNote.created_at.desc())).scalars()
    return [{"id": n.id, "body": n.body, "created_at": n.created_at, "author_id": n.author_id,
             "author_name": n.author.full_name if n.author else "Unknown"} for n in rows]


@router.post("/{patient_id}/notes", status_code=201)
def add_note(patient_id: int, data: NoteIn, cu: CurrentUser = Depends(require("patients.edit")), db: Session = Depends(get_db)):
    p = get_scoped(db, Patient, patient_id, cu, "Patient")
    n = PatientNote(clinic_id=cu.clinic_id, patient_id=p.id, author_id=cu.id, body=data.body.strip())
    db.add(n)
    db.commit()
    return {"id": n.id, "body": n.body, "created_at": n.created_at, "author_id": cu.id, "author_name": cu.user.full_name}


@router.delete("/{patient_id}/notes/{note_id}")
def delete_note(patient_id: int, note_id: int, cu: CurrentUser = Depends(require("patients.edit")), db: Session = Depends(get_db)):
    p = get_scoped(db, Patient, patient_id, cu, "Patient")
    n = db.get(PatientNote, note_id)
    if not n or n.patient_id != p.id:
        raise HTTPException(404, "Note not found.")
    if n.author_id != cu.id and not cu.has("patients.delete"):
        raise HTTPException(403, "You can only delete your own notes.")
    db.delete(n)
    db.commit()
    return {"message": "Note deleted."}


# ---------------------------------------------------------------- documents

def _doc_out(d: PatientDocument) -> dict:
    return {"id": d.id, "title": d.title, "category": d.category, "is_clinical": d.is_clinical,
            "original_filename": d.original_filename, "content_type": d.content_type, "size_bytes": d.size_bytes,
            "medical_record_id": d.medical_record_id, "created_at": d.created_at,
            "uploaded_by": d.uploaded_by.full_name if d.uploaded_by else None,
            "download_url": f"/api/patients/{d.patient_id}/documents/{d.id}/download"}


@router.get("/{patient_id}/documents")
def list_documents(patient_id: int, cu: CurrentUser = Depends(require("patients.view")), db: Session = Depends(get_db)):
    p = get_scoped(db, Patient, patient_id, cu, "Patient")
    stmt = select(PatientDocument).where(PatientDocument.patient_id == p.id).order_by(PatientDocument.created_at.desc())
    if not cu.has("medical_records.view"):
        stmt = stmt.where(PatientDocument.is_clinical.is_(False))
    return [_doc_out(d) for d in db.execute(stmt).scalars()]


@router.post("/{patient_id}/documents", status_code=201)
async def upload_document(
    patient_id: int, file: UploadFile = File(...), title: str = Form(..., min_length=1, max_length=200),
    category: str = Form("general"), medical_record_id: int | None = Form(None),
    cu: CurrentUser = Depends(require("patients.edit")), db: Session = Depends(get_db),
):
    p = get_scoped(db, Patient, patient_id, cu, "Patient")
    if category not in DOC_CATEGORIES:
        raise HTTPException(422, f"Category must be one of: {', '.join(sorted(DOC_CATEGORIES))}")
    is_clinical = category in CLINICAL_CATEGORIES or medical_record_id is not None
    if is_clinical and not cu.has("medical_records.edit"):
        raise HTTPException(403, "Only clinical staff can upload clinical documents.")
    if medical_record_id:
        rec = get_scoped(db, MedicalRecord, medical_record_id, cu, "Medical record")
        if rec.patient_id != p.id:
            raise HTTPException(422, "That medical record belongs to another patient.")
    rel, ctype, size = await storage.save_upload(file, f"{cu.clinic_id}/patients/{p.id}", storage.DOCUMENT_TYPES)
    d = PatientDocument(clinic_id=cu.clinic_id, patient_id=p.id, medical_record_id=medical_record_id, uploaded_by_id=cu.id,
                        title=title.strip(), category=category, is_clinical=is_clinical,
                        original_filename=(file.filename or "document")[:255], stored_path=rel, content_type=ctype, size_bytes=size)
    db.add(d)
    db.flush()
    audit(db, cu, "document.uploaded", "patient_document", d.id, {"patient_id": p.id, "clinical": is_clinical})
    db.commit()
    db.refresh(d)
    return _doc_out(d)


@router.get("/{patient_id}/documents/{doc_id}/download")
def download_document(patient_id: int, doc_id: int, cu: CurrentUser = Depends(require("patients.view")), db: Session = Depends(get_db)):
    p = get_scoped(db, Patient, patient_id, cu, "Patient")
    d = db.get(PatientDocument, doc_id)
    if not d or d.patient_id != p.id or d.clinic_id != cu.clinic_id:
        raise HTTPException(404, "Document not found.")
    if d.is_clinical and not cu.has("medical_records.view"):
        raise HTTPException(403, "You are not authorised to view clinical documents.")
    audit(db, cu, "document.downloaded", "patient_document", d.id, {"patient_id": p.id})
    db.commit()
    return FileResponse(storage.resolve(d.stored_path), media_type=d.content_type, filename=d.original_filename,
                        headers={"Cache-Control": "private, no-store"})


@router.delete("/{patient_id}/documents/{doc_id}")
def delete_document(patient_id: int, doc_id: int, cu: CurrentUser = Depends(require("patients.edit")), db: Session = Depends(get_db)):
    p = get_scoped(db, Patient, patient_id, cu, "Patient")
    d = db.get(PatientDocument, doc_id)
    if not d or d.patient_id != p.id:
        raise HTTPException(404, "Document not found.")
    if d.is_clinical and not cu.has("medical_records.edit"):
        raise HTTPException(403, "Only clinical staff can delete clinical documents.")
    storage.delete(d.stored_path)
    audit(db, cu, "document.deleted", "patient_document", d.id, {"patient_id": p.id})
    db.delete(d)
    db.commit()
    return {"message": "Document deleted."}
