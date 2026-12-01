from datetime import datetime

from pydantic import BaseModel, EmailStr, Field, field_validator

from app.core.permissions import ROLE_LABELS, Role, effective_permissions
from app.models import User

CLINIC_TYPES = [
    "general", "multi_specialty", "dental", "dermatology", "pediatrics", "cardiology", "orthopedics",
    "gynecology", "eye_care", "physiotherapy", "diagnostic", "other",
]


def _strip(v: str) -> str:
    return v.strip() if isinstance(v, str) else v


class RegisterIn(BaseModel):
    clinic_name: str = Field(min_length=2, max_length=200)
    clinic_type: str = "general"
    owner_name: str = Field(min_length=2, max_length=200)
    email: EmailStr
    phone: str = Field(min_length=5, max_length=40)
    address: str = Field(min_length=3, max_length=500)
    password: str = Field(min_length=8, max_length=128)
    timezone: str = "UTC"
    currency: str = Field(default="USD", max_length=8)

    _s = field_validator("clinic_name", "owner_name", "phone", "address", mode="before")(_strip)

    @field_validator("clinic_type")
    @classmethod
    def _ct(cls, v: str) -> str:
        if v not in CLINIC_TYPES:
            raise ValueError(f"Clinic type must be one of: {', '.join(CLINIC_TYPES)}")
        return v


class LoginIn(BaseModel):
    email: EmailStr
    password: str = Field(min_length=1, max_length=128)
    remember_me: bool = False


class RefreshIn(BaseModel):
    refresh_token: str | None = None


class EmailIn(BaseModel):
    email: EmailStr


class TokenIn(BaseModel):
    token: str = Field(min_length=10, max_length=200)


class ResetPasswordIn(BaseModel):
    token: str = Field(min_length=10, max_length=200)
    password: str = Field(min_length=8, max_length=128)


class ChangePasswordIn(BaseModel):
    current_password: str = Field(min_length=1, max_length=128)
    new_password: str = Field(min_length=8, max_length=128)


class AcceptInviteIn(BaseModel):
    token: str = Field(min_length=10, max_length=200)
    password: str = Field(min_length=8, max_length=128)
    full_name: str | None = Field(default=None, max_length=200)


class ProfileUpdateIn(BaseModel):
    full_name: str = Field(min_length=2, max_length=200)
    phone: str = Field(default="", max_length=40)
    job_title: str = Field(default="", max_length=120)
    preferences: dict | None = None


def user_out(u: User) -> dict:
    perms = effective_permissions(u.role, u.extra_permissions, u.revoked_permissions)
    try:
        role_label = ROLE_LABELS[Role(u.role)]
    except ValueError:
        role_label = u.role
    return {
        "id": u.id,
        "clinic_id": u.clinic_id,
        "email": u.email,
        "full_name": u.full_name,
        "phone": u.phone,
        "role": u.role,
        "role_label": role_label,
        "job_title": u.job_title,
        "department_id": u.department_id,
        "department_name": u.department.name if u.department else None,
        "status": u.status,
        "email_verified": u.email_verified,
        "has_avatar": bool(u.avatar_path),
        "avatar_url": f"/api/files/avatar/{u.id}" if u.avatar_path else None,
        "last_login_at": u.last_login_at,
        "last_login_ip": u.last_login_ip,
        "created_at": u.created_at,
        "permissions": sorted(perms),
        "extra_permissions": u.extra_permissions or [],
        "revoked_permissions": u.revoked_permissions or [],
        "preferences": u.preferences or {},
    }


class SessionOut(BaseModel):
    id: int
    ip_address: str
    user_agent: str
    created_at: datetime
    last_used_at: datetime
    expires_at: datetime
    remember_me: bool
    current: bool = False
