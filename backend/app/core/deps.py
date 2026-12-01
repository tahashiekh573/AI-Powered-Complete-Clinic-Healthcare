"""Request dependencies: authentication, permission checks and tenant-scoped lookups."""
from dataclasses import dataclass, field
from typing import Any, TypeVar

from fastapi import Depends, HTTPException, Request, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.permissions import Role, effective_permissions
from app.core.security import decode_access_token
from app.models import Clinic, User, UserSession
from app.models.base import utcnow

ACCESS_COOKIE = "tcms_access"
REFRESH_COOKIE = "tcms_refresh"

T = TypeVar("T")


@dataclass
class CurrentUser:
    user: User
    permissions: set[str]
    session_id: int
    ip: str = ""
    user_agent: str = ""
    clinic: Clinic | None = None
    extra: dict[str, Any] = field(default_factory=dict)

    @property
    def id(self) -> int:
        return self.user.id

    @property
    def clinic_id(self) -> int:
        if self.user.clinic_id is None:
            raise HTTPException(status.HTTP_403_FORBIDDEN, "This action requires a clinic account.")
        return self.user.clinic_id

    @property
    def role(self) -> str:
        return self.user.role

    def has(self, perm: str) -> bool:
        return perm in self.permissions


def client_ip(request: Request) -> str:
    fwd = request.headers.get("x-forwarded-for")
    if fwd:
        return fwd.split(",")[0].strip()[:64]
    return (request.client.host if request.client else "")[:64]


def _extract_token(request: Request) -> str | None:
    auth = request.headers.get("authorization", "")
    if auth.lower().startswith("bearer "):
        return auth[7:].strip()
    return request.cookies.get(ACCESS_COOKIE)


def get_current_user(request: Request, db: Session = Depends(get_db)) -> CurrentUser:
    token = _extract_token(request)
    unauthorized = HTTPException(
        status.HTTP_401_UNAUTHORIZED,
        "Your session has expired or you are not signed in. Please sign in again.",
        headers={"WWW-Authenticate": "Bearer"},
    )
    if not token:
        raise unauthorized
    payload = decode_access_token(token)
    if not payload:
        raise unauthorized
    session = db.get(UserSession, payload.get("sid"))
    if not session or session.revoked_at is not None or session.expires_at < utcnow():
        raise unauthorized
    user = db.get(User, int(payload["sub"]))
    if not user or user.status != "active":
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Your account is not active. Contact your clinic administrator.")
    clinic = None
    if user.clinic_id is not None:
        clinic = db.get(Clinic, user.clinic_id)
        if not clinic or not clinic.is_active:
            raise HTTPException(status.HTTP_403_FORBIDDEN, "This clinic account is suspended.")
    perms = effective_permissions(user.role, user.extra_permissions, user.revoked_permissions)
    cu = CurrentUser(
        user=user, permissions=perms, session_id=session.id, clinic=clinic,
        ip=client_ip(request), user_agent=request.headers.get("user-agent", "")[:400],
    )
    request.state.current_user = cu
    return cu


def require(*perms: str):
    """Dependency factory: user must hold ALL listed permissions."""

    def checker(cu: CurrentUser = Depends(get_current_user)) -> CurrentUser:
        missing = [p for p in perms if p not in cu.permissions]
        if missing:
            raise HTTPException(
                status.HTTP_403_FORBIDDEN,
                f"You do not have permission to perform this action (requires: {', '.join(missing)}).",
            )
        if cu.user.clinic_id is None and cu.role != Role.SUPER_ADMIN.value:
            raise HTTPException(status.HTTP_403_FORBIDDEN, "No clinic associated with this account.")
        return cu

    return checker


def require_clinic_user(cu: CurrentUser = Depends(get_current_user)) -> CurrentUser:
    _ = cu.clinic_id  # raises for platform-only accounts
    return cu


def require_super_admin(cu: CurrentUser = Depends(get_current_user)) -> CurrentUser:
    if cu.role != Role.SUPER_ADMIN.value:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Platform administrators only.")
    return cu


def get_scoped(db: Session, model: type[T], obj_id: int, cu: CurrentUser, label: str | None = None) -> T:
    """Fetch a tenant-owned row by id, enforcing clinic isolation. Returns 404 for other clinics' rows."""
    obj = db.execute(
        select(model).where(model.id == obj_id, model.clinic_id == cu.clinic_id)  # type: ignore[attr-defined]
    ).scalar_one_or_none()
    if obj is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"{label or model.__name__} not found.")
    return obj
