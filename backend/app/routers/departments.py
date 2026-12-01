"""Departments & services."""
from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.deps import CurrentUser, get_scoped, require, require_clinic_user
from app.models import Department, Doctor, Service
from app.schemas.common import money
from app.services.audit import activity, audit

router = APIRouter(tags=["Departments & Services"])


class DepartmentIn(BaseModel):
    name: str = Field(min_length=2, max_length=120)
    description: str = Field(default="", max_length=2000)
    color: str = Field(default="#0ea5e9", pattern=r"^#[0-9a-fA-F]{6}$")
    is_active: bool = True


class AssignDoctorsIn(BaseModel):
    doctor_ids: list[int]


class ServiceIn(BaseModel):
    name: str = Field(min_length=2, max_length=160)
    department_id: int | None = None
    description: str = Field(default="", max_length=2000)
    code: str = Field(default="", max_length=40)
    price: float = Field(ge=0, le=10_000_000)
    duration_minutes: int = Field(default=30, ge=5, le=480)
    is_consultation: bool = False
    is_active: bool = True


def dept_out(d: Department, doctors: int = 0, services: int = 0) -> dict:
    return {"id": d.id, "name": d.name, "description": d.description, "color": d.color, "is_active": d.is_active,
            "doctor_count": doctors, "service_count": services, "created_at": d.created_at}


def service_out(s: Service) -> dict:
    return {"id": s.id, "name": s.name, "department_id": s.department_id,
            "department_name": s.department.name if s.department else None, "description": s.description,
            "code": s.code, "price": money(s.price), "duration_minutes": s.duration_minutes,
            "is_consultation": s.is_consultation, "is_active": s.is_active}


@router.get("/departments")
def list_departments(include_inactive: bool = True, cu: CurrentUser = Depends(require_clinic_user), db: Session = Depends(get_db)):
    stmt = select(Department).where(Department.clinic_id == cu.clinic_id).order_by(Department.name)
    if not include_inactive:
        stmt = stmt.where(Department.is_active.is_(True))
    depts = db.execute(stmt).scalars().all()
    dc = dict(db.execute(select(Doctor.department_id, func.count(Doctor.id)).where(
        Doctor.clinic_id == cu.clinic_id, Doctor.is_active.is_(True)).group_by(Doctor.department_id)).all())
    sc = dict(db.execute(select(Service.department_id, func.count(Service.id)).where(
        Service.clinic_id == cu.clinic_id).group_by(Service.department_id)).all())
    return [dept_out(d, dc.get(d.id, 0), sc.get(d.id, 0)) for d in depts]


@router.post("/departments", status_code=201)
def create_department(data: DepartmentIn, cu: CurrentUser = Depends(require("departments.manage")), db: Session = Depends(get_db)):
    d = Department(clinic_id=cu.clinic_id, **data.model_dump())
    db.add(d)
    try:
        db.flush()
    except IntegrityError:
        db.rollback()
        raise HTTPException(409, f"A department named '{data.name}' already exists.")
    activity(db, cu, "department.created", f"Department {d.name} created", "department", d.id)
    db.commit()
    return dept_out(d)


@router.put("/departments/{dept_id}")
def update_department(dept_id: int, data: DepartmentIn, cu: CurrentUser = Depends(require("departments.manage")), db: Session = Depends(get_db)):
    d = get_scoped(db, Department, dept_id, cu, "Department")
    for k, v in data.model_dump().items():
        setattr(d, k, v)
    try:
        db.flush()
    except IntegrityError:
        db.rollback()
        raise HTTPException(409, f"A department named '{data.name}' already exists.")
    activity(db, cu, "settings.updated", f"Department {d.name} updated", "department", d.id)
    db.commit()
    return dept_out(d)


@router.delete("/departments/{dept_id}")
def delete_department(dept_id: int, cu: CurrentUser = Depends(require("departments.manage")), db: Session = Depends(get_db)):
    d = get_scoped(db, Department, dept_id, cu, "Department")
    in_use = db.scalar(select(func.count(Doctor.id)).where(Doctor.department_id == d.id))
    if in_use:
        raise HTTPException(409, f"{in_use} doctor(s) are assigned to this department. Reassign them or deactivate the department instead.")
    audit(db, cu, "department.deleted", "department", d.id)
    db.delete(d)
    db.commit()
    return {"message": "Department deleted."}


@router.post("/departments/{dept_id}/doctors")
def assign_doctors(dept_id: int, data: AssignDoctorsIn, cu: CurrentUser = Depends(require("departments.manage")), db: Session = Depends(get_db)):
    d = get_scoped(db, Department, dept_id, cu, "Department")
    docs = db.execute(select(Doctor).where(Doctor.clinic_id == cu.clinic_id, Doctor.id.in_(data.doctor_ids))).scalars().all()
    if len(docs) != len(set(data.doctor_ids)):
        raise HTTPException(404, "One or more doctors were not found.")
    for doc in docs:
        doc.department_id = d.id
    activity(db, cu, "department.doctors_assigned", f"{len(docs)} doctor(s) assigned to {d.name}", "department", d.id)
    db.commit()
    return {"message": f"{len(docs)} doctor(s) assigned to {d.name}."}


# ---------------------------------------------------------------- services

@router.get("/services")
def list_services(
    department_id: int | None = None, active: bool | None = None, search: str | None = Query(None, max_length=100),
    cu: CurrentUser = Depends(require_clinic_user), db: Session = Depends(get_db),
):
    stmt = select(Service).where(Service.clinic_id == cu.clinic_id).order_by(Service.name)
    if department_id:
        stmt = stmt.where(Service.department_id == department_id)
    if active is not None:
        stmt = stmt.where(Service.is_active.is_(active))
    if search:
        like = f"%{search.strip()}%"
        stmt = stmt.where(or_(Service.name.ilike(like), Service.code.ilike(like)))
    return [service_out(s) for s in db.execute(stmt).scalars()]


def _check_dept(db: Session, cu: CurrentUser, dept_id: int | None) -> None:
    if dept_id is not None:
        get_scoped(db, Department, dept_id, cu, "Department")


@router.post("/services", status_code=201)
def create_service(data: ServiceIn, cu: CurrentUser = Depends(require("departments.manage")), db: Session = Depends(get_db)):
    _check_dept(db, cu, data.department_id)
    s = Service(clinic_id=cu.clinic_id, **data.model_dump())
    db.add(s)
    db.flush()
    activity(db, cu, "service.created", f"Service {s.name} created", "service", s.id)
    db.commit()
    db.refresh(s)
    return service_out(s)


@router.put("/services/{service_id}")
def update_service(service_id: int, data: ServiceIn, cu: CurrentUser = Depends(require("departments.manage")), db: Session = Depends(get_db)):
    s = get_scoped(db, Service, service_id, cu, "Service")
    _check_dept(db, cu, data.department_id)
    for k, v in data.model_dump().items():
        setattr(s, k, v)
    activity(db, cu, "settings.updated", f"Service {s.name} updated", "service", s.id)
    db.commit()
    db.refresh(s)
    return service_out(s)


@router.patch("/services/{service_id}/toggle")
def toggle_service(service_id: int, cu: CurrentUser = Depends(require("departments.manage")), db: Session = Depends(get_db)):
    s = get_scoped(db, Service, service_id, cu, "Service")
    s.is_active = not s.is_active
    activity(db, cu, "settings.updated", f"Service {s.name} {'activated' if s.is_active else 'deactivated'}", "service", s.id)
    db.commit()
    return service_out(s)


@router.delete("/services/{service_id}")
def delete_service(service_id: int, cu: CurrentUser = Depends(require("departments.manage")), db: Session = Depends(get_db)):
    s = get_scoped(db, Service, service_id, cu, "Service")
    audit(db, cu, "service.deleted", "service", s.id)
    db.delete(s)
    db.commit()
    return {"message": "Service deleted."}
