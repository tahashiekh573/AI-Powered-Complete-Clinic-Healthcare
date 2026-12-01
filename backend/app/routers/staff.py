"""Staff management: invitations, roles, permission overrides, status and activity."""
from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, EmailStr, Field
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.deps import CurrentUser, get_scoped, require
from app.core.permissions import ASSIGNABLE_ROLES, PERMISSIONS, ROLE_LABELS, ROLE_PERMISSIONS, Role
from app.models import ActivityLog, AuditLog, Department, Doctor, User, UserSession
from app.models.base import utcnow
from app.schemas.auth import user_out
from app.schemas.common import page_of, paginate
from app.services.audit import activity, audit
from app.services.clinic import enforce_plan_limit
from app.services.staff import invite_user, issue_invite

router = APIRouter(prefix="/staff", tags=["Staff"])


class InviteIn(BaseModel):
    email: EmailStr
    full_name: str = Field(min_length=2, max_length=200)
    role: str
    phone: str = Field(default="", max_length=40)
    job_title: str = Field(default="", max_length=120)
    department_id: int | None = None
    create_doctor_profile: bool = True


class StaffUpdateIn(BaseModel):
    full_name: str = Field(min_length=2, max_length=200)
    phone: str = Field(default="", max_length=40)
    job_title: str = Field(default="", max_length=120)
    department_id: int | None = None
    role: str


class PermissionsIn(BaseModel):
    extra_permissions: list[str] = []
    revoked_permissions: list[str] = []


class StatusIn(BaseModel):
    status: str = Field(pattern="^(active|inactive|suspended)$")


def _check_role(role: str, cu: CurrentUser) -> None:
    if role not in [r.value for r in ASSIGNABLE_ROLES]:
        raise HTTPException(422, f"Role must be one of: {', '.join(r.value for r in ASSIGNABLE_ROLES)}")
    if role == Role.ADMIN.value and cu.role not in (Role.OWNER.value, Role.SUPER_ADMIN.value):
        raise HTTPException(403, "Only the clinic owner can assign the Administrator role.")


def _guard_target(cu: CurrentUser, target: User) -> None:
    if target.id == cu.id:
        raise HTTPException(409, "You cannot change your own role, permissions or status.")
    if target.role == Role.OWNER.value:
        raise HTTPException(403, "The clinic owner account cannot be modified by other users.")
    if target.role == Role.ADMIN.value and cu.role != Role.OWNER.value:
        raise HTTPException(403, "Only the clinic owner can modify administrators.")


@router.get("/roles")
def roles(cu: CurrentUser = Depends(require("staff.view"))):
    return {
        "roles": [{"key": r.value, "label": ROLE_LABELS[r], "permissions": sorted(ROLE_PERMISSIONS[r]),
                   "assignable": r in ASSIGNABLE_ROLES} for r in Role if r != Role.SUPER_ADMIN],
        "permissions": [{"key": k, "label": v, "group": k.split(".")[0]} for k, v in PERMISSIONS.items()],
    }


@router.get("")
def list_staff(search: str | None = Query(None, max_length=100), role: str | None = None, status: str | None = None,
               department_id: int | None = None, page: int = 1, page_size: int = 25,
               cu: CurrentUser = Depends(require("staff.view")), db: Session = Depends(get_db)):
    stmt = select(User).where(User.clinic_id == cu.clinic_id)
    if search:
        like = f"%{search.strip()}%"
        stmt = stmt.where(or_(User.full_name.ilike(like), User.email.ilike(like), User.phone.ilike(like)))
    if role:
        stmt = stmt.where(User.role == role)
    if status:
        stmt = stmt.where(User.status == status)
    if department_id:
        stmt = stmt.where(User.department_id == department_id)
    rows, total, pages = paginate(db, stmt.order_by(User.full_name), page, page_size)
    show_private = cu.has("staff.manage")
    items = []
    for u in rows:
        o = user_out(u)
        if not show_private:
            for k in ("last_login_ip", "extra_permissions", "revoked_permissions", "permissions"):
                o.pop(k, None)
        items.append(o)
    return page_of(items, total, page, page_size, pages)


@router.post("/invite", status_code=201)
def invite(data: InviteIn, cu: CurrentUser = Depends(require("staff.manage")), db: Session = Depends(get_db)):
    _check_role(data.role, cu)
    if data.department_id:
        get_scoped(db, Department, data.department_id, cu, "Department")
    user, mail = invite_user(db, cu, email=data.email, full_name=data.full_name, role=data.role, phone=data.phone,
                             job_title=data.job_title, department_id=data.department_id)
    if data.role == Role.DOCTOR.value and data.create_doctor_profile:
        enforce_plan_limit(db, cu.clinic_id, "doctors")
        from app.routers.doctors import DEFAULT_WEEK, _replace_schedule
        d = Doctor(clinic_id=cu.clinic_id, user_id=user.id, full_name=user.full_name, email=user.email, phone=user.phone,
                   department_id=data.department_id, specialization=data.job_title)
        db.add(d)
        _replace_schedule(d, DEFAULT_WEEK)
    db.commit()
    db.refresh(user)
    msg = "Invitation email sent." if mail["email_delivery"] == "sent" else \
        "User created, but the invitation email could not be sent because email delivery is not configured. Share the invite link manually."
    return {"user": user_out(user), "invitation": mail, "message": msg}


@router.post("/{user_id}/resend-invite")
def resend_invite(user_id: int, cu: CurrentUser = Depends(require("staff.manage")), db: Session = Depends(get_db)):
    u = get_scoped(db, User, user_id, cu, "Staff member")
    if u.status != "invited":
        raise HTTPException(409, "This user has already accepted the invitation.")
    mail = issue_invite(db, cu, u)
    db.commit()
    return {"invitation": mail, "message": "Invitation resent." if mail["email_delivery"] == "sent" else "Email not configured — share the link manually."}


@router.get("/{user_id}")
def get_staff(user_id: int, cu: CurrentUser = Depends(require("staff.view")), db: Session = Depends(get_db)):
    u = get_scoped(db, User, user_id, cu, "Staff member")
    out = user_out(u)
    doctor = db.execute(select(Doctor).where(Doctor.user_id == u.id)).scalar_one_or_none()
    out["doctor_id"] = doctor.id if doctor else None
    acts = db.execute(select(ActivityLog).where(ActivityLog.user_id == u.id, ActivityLog.clinic_id == cu.clinic_id)
                      .order_by(ActivityLog.created_at.desc()).limit(25)).scalars()
    out["activity"] = [{"id": a.id, "message": a.message, "action": a.action, "created_at": a.created_at} for a in acts]
    if cu.has("audit.view"):
        logins = db.execute(select(AuditLog).where(AuditLog.user_id == u.id, AuditLog.action.like("auth.%"))
                            .order_by(AuditLog.created_at.desc()).limit(10)).scalars()
        out["security_events"] = [{"action": a.action, "ip_address": a.ip_address, "created_at": a.created_at} for a in logins]
    if not cu.has("staff.manage"):
        out.pop("last_login_ip", None)
    return out


@router.put("/{user_id}")
def update_staff(user_id: int, data: StaffUpdateIn, cu: CurrentUser = Depends(require("staff.manage")), db: Session = Depends(get_db)):
    u = get_scoped(db, User, user_id, cu, "Staff member")
    if u.id == cu.id or u.role == Role.OWNER.value:
        if data.role != u.role:
            raise HTTPException(409, "You cannot change this account's role.")
    else:
        _guard_target(cu, u)
        _check_role(data.role, cu)
    if data.department_id:
        get_scoped(db, Department, data.department_id, cu, "Department")
    old_role = u.role
    u.full_name, u.phone, u.job_title, u.department_id, u.role = data.full_name.strip(), data.phone, data.job_title, data.department_id, data.role
    if old_role != data.role:
        audit(db, cu, "staff.role_changed", "user", u.id, {"from": old_role, "to": data.role})
    activity(db, cu, "staff.updated", f"{u.full_name}'s profile updated", "user", u.id)
    db.commit()
    return user_out(u)


@router.put("/{user_id}/permissions")
def set_permissions(user_id: int, data: PermissionsIn, cu: CurrentUser = Depends(require("staff.manage")), db: Session = Depends(get_db)):
    u = get_scoped(db, User, user_id, cu, "Staff member")
    _guard_target(cu, u)
    unknown = (set(data.extra_permissions) | set(data.revoked_permissions)) - set(PERMISSIONS)
    if unknown:
        raise HTTPException(422, f"Unknown permissions: {', '.join(sorted(unknown))}")
    sensitive = {"subscription.manage", "data.export", "staff.manage", "billing.refund", "audit.view"}
    if cu.role != Role.OWNER.value and set(data.extra_permissions) & sensitive:
        raise HTTPException(403, "Only the clinic owner can grant sensitive permissions.")
    u.extra_permissions, u.revoked_permissions = sorted(set(data.extra_permissions)), sorted(set(data.revoked_permissions))
    audit(db, cu, "staff.permissions_changed", "user", u.id, {"granted": u.extra_permissions, "revoked": u.revoked_permissions})
    activity(db, cu, "settings.updated", f"Permissions updated for {u.full_name}", "user", u.id)
    db.commit()
    return user_out(u)


@router.post("/{user_id}/status")
def set_status(user_id: int, data: StatusIn, cu: CurrentUser = Depends(require("staff.manage")), db: Session = Depends(get_db)):
    u = get_scoped(db, User, user_id, cu, "Staff member")
    _guard_target(cu, u)
    if data.status == "active" and u.status == "inactive":
        enforce_plan_limit(db, cu.clinic_id, "staff")
    if u.status == "invited" and data.status == "active":
        raise HTTPException(409, "This user hasn't accepted their invitation yet. Resend the invite instead.")
    u.status = data.status
    if data.status != "active":
        for s in db.execute(select(UserSession).where(UserSession.user_id == u.id, UserSession.revoked_at.is_(None))).scalars():
            s.revoked_at = utcnow()
    audit(db, cu, f"staff.{data.status}", "user", u.id)
    activity(db, cu, "staff.status_changed", f"{u.full_name} {'reactivated' if data.status == 'active' else 'deactivated'}", "user", u.id)
    db.commit()
    return user_out(u)


@router.delete("/{user_id}")
def remove_staff(user_id: int, cu: CurrentUser = Depends(require("staff.manage")), db: Session = Depends(get_db)):
    u = get_scoped(db, User, user_id, cu, "Staff member")
    _guard_target(cu, u)
    if u.status == "invited" and not u.last_login_at:
        audit(db, cu, "staff.invite_cancelled", "user", u.id)
        doc = db.execute(select(Doctor).where(Doctor.user_id == u.id)).scalar_one_or_none()
        if doc:
            doc.user_id = None
        db.delete(u)
        db.commit()
        return {"message": "Invitation cancelled and user removed."}
    # Preserve history: deactivate instead of deleting staff who have used the system.
    u.status = "inactive"
    for s in db.execute(select(UserSession).where(UserSession.user_id == u.id, UserSession.revoked_at.is_(None))).scalars():
        s.revoked_at = utcnow()
    audit(db, cu, "staff.removed", "user", u.id)
    db.commit()
    return {"message": f"{u.full_name} has been deactivated. Their history is preserved."}
