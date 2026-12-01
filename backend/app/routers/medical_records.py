"""Medical records — restricted to clinical staff, with every access written to the audit log."""
from datetime import date

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.deps import CurrentUser, get_scoped, require
from app.models import Appointment, Doctor, MedicalRecord, Patient, PatientDocument
from app.schemas.common import page_of, paginate
from app.services.audit import activity, audit
from app.services.clinic import clinic_now

router = APIRouter(prefix="/medical-records", tags=["Medical Records"])

RECORD_TYPES = ["visit_note", "history", "observation", "lab_result", "procedure", "other"]
PRIVILEGED_ROLES = {"owner", "admin"}


class RecordIn(BaseModel):
    patient_id: int
    doctor_id: int | None = None
    appointment_id: int | None = None
    record_type: str = Field(default="visit_note")
    visit_date: date | None = None
    title: str = Field(min_length=2, max_length=200)
    chief_complaint: str = Field(default="", max_length=5000)
    observations: str = Field(default="", max_length=20000)
    assessment: str = Field(default="", max_length=10000)
    plan: str = Field(default="", max_length=10000)
    vitals: dict[str, str | float | int | None] = Field(default_factory=dict)
    is_confidential: bool = False


def _can_view(cu: CurrentUser, r: MedicalRecord) -> bool:
    if not r.is_confidential:
        return True
    return cu.role in PRIVILEGED_ROLES or r.author_id == cu.id or (r.doctor is not None and r.doctor.user_id == cu.id)


def _can_edit(cu: CurrentUser, r: MedicalRecord) -> bool:
    return cu.role in PRIVILEGED_ROLES or r.author_id == cu.id or (r.doctor is not None and r.doctor.user_id == cu.id)


ALLOWED_VITALS = {"blood_pressure", "pulse", "temperature", "respiratory_rate", "spo2", "weight", "height", "bmi", "blood_sugar"}


def record_out(r: MedicalRecord, cu: CurrentUser, full: bool = True) -> dict:
    out = {
        "id": r.id, "patient_id": r.patient_id, "patient_name": r.patient.full_name, "patient_code": r.patient.patient_code,
        "doctor_id": r.doctor_id, "doctor_name": r.doctor.full_name if r.doctor else None, "appointment_id": r.appointment_id,
        "record_type": r.record_type, "visit_date": r.visit_date, "title": r.title, "is_confidential": r.is_confidential,
        "author_name": r.author.full_name if r.author else None, "created_at": r.created_at, "updated_at": r.updated_at,
        "can_edit": _can_edit(cu, r),
    }
    if full:
        out.update({"chief_complaint": r.chief_complaint, "observations": r.observations, "assessment": r.assessment,
                    "plan": r.plan, "vitals": r.vitals or {}})
    return out


def _validate_refs(db: Session, cu: CurrentUser, data: RecordIn) -> Patient:
    if data.record_type not in RECORD_TYPES:
        raise HTTPException(422, f"Record type must be one of: {', '.join(RECORD_TYPES)}")
    bad = set(data.vitals) - ALLOWED_VITALS
    if bad:
        raise HTTPException(422, f"Unknown vitals: {', '.join(sorted(bad))}")
    patient = get_scoped(db, Patient, data.patient_id, cu, "Patient")
    if data.doctor_id:
        get_scoped(db, Doctor, data.doctor_id, cu, "Doctor")
    if data.appointment_id:
        a = get_scoped(db, Appointment, data.appointment_id, cu, "Appointment")
        if a.patient_id != patient.id:
            raise HTTPException(422, "The selected appointment belongs to another patient.")
    return patient


@router.get("/meta")
def meta(_: CurrentUser = Depends(require("medical_records.view"))):
    return {"record_types": RECORD_TYPES, "vitals": sorted(ALLOWED_VITALS)}


@router.get("")
def list_records(
    patient_id: int | None = None, doctor_id: int | None = None, record_type: str | None = None,
    search: str | None = Query(None, max_length=100), start: date | None = None, end: date | None = None,
    page: int = 1, page_size: int = 20, cu: CurrentUser = Depends(require("medical_records.view")), db: Session = Depends(get_db),
):
    stmt = select(MedicalRecord).where(MedicalRecord.clinic_id == cu.clinic_id)
    if patient_id:
        stmt = stmt.where(MedicalRecord.patient_id == patient_id)
    if doctor_id:
        stmt = stmt.where(MedicalRecord.doctor_id == doctor_id)
    if record_type:
        stmt = stmt.where(MedicalRecord.record_type == record_type)
    if start:
        stmt = stmt.where(MedicalRecord.visit_date >= start)
    if end:
        stmt = stmt.where(MedicalRecord.visit_date <= end)
    if search:
        like = f"%{search.strip()}%"
        stmt = stmt.join(Patient, Patient.id == MedicalRecord.patient_id).where(or_(
            MedicalRecord.title.ilike(like), Patient.first_name.ilike(like), Patient.last_name.ilike(like), Patient.patient_code.ilike(like)))
    # Confidential records are hidden from staff who aren't the author / treating doctor / admin.
    if cu.role not in PRIVILEGED_ROLES:
        my_doctor_ids = select(Doctor.id).where(Doctor.user_id == cu.id)
        stmt = stmt.where(or_(MedicalRecord.is_confidential.is_(False), MedicalRecord.author_id == cu.id,
                              MedicalRecord.doctor_id.in_(my_doctor_ids)))
    stmt = stmt.order_by(MedicalRecord.visit_date.desc(), MedicalRecord.id.desc())
    rows, total, pages = paginate(db, stmt, page, page_size)
    audit(db, cu, "medical_records.listed", "patient" if patient_id else "medical_record", patient_id, {"count": len(rows)})
    db.commit()
    return page_of([record_out(r, cu, full=bool(patient_id)) for r in rows], total, page, page_size, pages)


@router.post("", status_code=201)
def create_record(data: RecordIn, cu: CurrentUser = Depends(require("medical_records.edit")), db: Session = Depends(get_db)):
    patient = _validate_refs(db, cu, data)
    doctor_id = data.doctor_id
    if not doctor_id:
        mine = db.execute(select(Doctor.id).where(Doctor.user_id == cu.id)).scalar_one_or_none()
        doctor_id = mine
    r = MedicalRecord(clinic_id=cu.clinic_id, author_id=cu.id, **{**data.model_dump(), "doctor_id": doctor_id,
                      "visit_date": data.visit_date or clinic_now(cu.clinic).date()})
    db.add(r)
    db.flush()
    audit(db, cu, "medical_record.created", "medical_record", r.id, {"patient_id": patient.id})
    activity(db, cu, "medical_record.created", f"Medical record added for {patient.full_name}", "patient", patient.id)
    db.commit()
    db.refresh(r)
    return record_out(r, cu)


@router.get("/{record_id}")
def get_record(record_id: int, cu: CurrentUser = Depends(require("medical_records.view")), db: Session = Depends(get_db)):
    r = get_scoped(db, MedicalRecord, record_id, cu, "Medical record")
    if not _can_view(cu, r):
        audit(db, cu, "medical_record.access_denied", "medical_record", r.id)
        db.commit()
        raise HTTPException(403, "This record is marked confidential. Only the author, treating doctor or an administrator can open it.")
    audit(db, cu, "medical_record.viewed", "medical_record", r.id, {"patient_id": r.patient_id})
    db.commit()
    docs = db.execute(select(PatientDocument).where(PatientDocument.medical_record_id == r.id)).scalars()
    return {**record_out(r, cu), "documents": [{"id": d.id, "title": d.title, "content_type": d.content_type,
                                                 "download_url": f"/api/patients/{d.patient_id}/documents/{d.id}/download"} for d in docs]}


@router.put("/{record_id}")
def update_record(record_id: int, data: RecordIn, cu: CurrentUser = Depends(require("medical_records.edit")), db: Session = Depends(get_db)):
    r = get_scoped(db, MedicalRecord, record_id, cu, "Medical record")
    if not _can_edit(cu, r):
        raise HTTPException(403, "Only the author, treating doctor or an administrator can edit this record.")
    if data.patient_id != r.patient_id:
        raise HTTPException(422, "A record cannot be moved to a different patient.")
    _validate_refs(db, cu, data)
    for k, v in data.model_dump(exclude={"patient_id"}).items():
        if k == "visit_date" and v is None:
            continue
        setattr(r, k, v)
    audit(db, cu, "medical_record.updated", "medical_record", r.id, {"patient_id": r.patient_id})
    db.commit()
    db.refresh(r)
    return record_out(r, cu)


@router.delete("/{record_id}")
def delete_record(record_id: int, cu: CurrentUser = Depends(require("medical_records.edit", "settings.manage")), db: Session = Depends(get_db)):
    r = get_scoped(db, MedicalRecord, record_id, cu, "Medical record")
    audit(db, cu, "medical_record.deleted", "medical_record", r.id, {"patient_id": r.patient_id})
    db.delete(r)
    db.commit()
    return {"message": "Medical record deleted."}
