"""Role-based access control: roles, permissions and the default role matrix."""
from enum import Enum


class Role(str, Enum):
    SUPER_ADMIN = "super_admin"
    OWNER = "owner"
    ADMIN = "admin"
    DOCTOR = "doctor"
    RECEPTIONIST = "receptionist"
    NURSE = "nurse"
    ACCOUNTANT = "accountant"


ROLE_LABELS = {
    Role.SUPER_ADMIN: "Super Admin",
    Role.OWNER: "Clinic Owner",
    Role.ADMIN: "Clinic Administrator",
    Role.DOCTOR: "Doctor",
    Role.RECEPTIONIST: "Receptionist",
    Role.NURSE: "Nurse",
    Role.ACCOUNTANT: "Accountant",
}

# permission -> human description
PERMISSIONS: dict[str, str] = {
    "dashboard.view": "View dashboard",
    "patients.view": "View patients",
    "patients.create": "Register patients",
    "patients.edit": "Edit patients",
    "patients.delete": "Archive / delete patients",
    "medical_records.view": "View medical records",
    "medical_records.edit": "Create / edit medical records",
    "appointments.view": "View appointments",
    "appointments.manage": "Book / change appointments",
    "doctors.view": "View doctors",
    "doctors.manage": "Manage doctors & schedules",
    "staff.view": "View staff",
    "staff.manage": "Manage staff, roles & invitations",
    "reception.manage": "Front desk: check-in & queue",
    "billing.view": "View invoices & payments",
    "billing.manage": "Create invoices & record payments",
    "billing.refund": "Authorize refunds",
    "departments.manage": "Manage departments & services",
    "reports.view": "View operational reports",
    "reports.financial": "View financial reports",
    "inventory.view": "View inventory",
    "inventory.manage": "Manage inventory",
    "tasks.manage": "Create & assign tasks",
    "notifications.manage": "Configure notifications & templates",
    "settings.view": "View clinic settings",
    "settings.manage": "Change clinic settings",
    "audit.view": "View audit logs",
    "subscription.manage": "Manage subscription",
    "data.export": "Export clinic data",
    "database.view": "Browse the database (read-only, secrets masked)",
    "ai.use": "Use Taha AI Assistant",
}

ALL = set(PERMISSIONS)

ROLE_PERMISSIONS: dict[Role, set[str]] = {
    Role.SUPER_ADMIN: set(ALL),
    Role.OWNER: set(ALL),
    Role.ADMIN: ALL - {"subscription.manage", "data.export", "database.view"},
    Role.DOCTOR: {
        "dashboard.view", "patients.view", "patients.create", "patients.edit",
        "medical_records.view", "medical_records.edit",
        "appointments.view", "appointments.manage", "doctors.view", "staff.view",
        "billing.view", "reports.view", "inventory.view", "tasks.manage", "settings.view", "ai.use",
    },
    Role.NURSE: {
        "dashboard.view", "patients.view", "patients.create", "patients.edit",
        "medical_records.view", "medical_records.edit",
        "appointments.view", "appointments.manage", "doctors.view", "staff.view",
        "reception.manage", "inventory.view", "inventory.manage", "tasks.manage", "settings.view", "ai.use",
    },
    Role.RECEPTIONIST: {
        "dashboard.view", "patients.view", "patients.create", "patients.edit",
        "appointments.view", "appointments.manage", "doctors.view", "staff.view",
        "reception.manage", "billing.view", "billing.manage", "reports.view",
        "tasks.manage", "settings.view", "ai.use",
    },
    Role.ACCOUNTANT: {
        "dashboard.view", "patients.view", "appointments.view", "doctors.view", "staff.view",
        "billing.view", "billing.manage", "reports.view", "reports.financial",
        "inventory.view", "tasks.manage", "settings.view", "ai.use",
    },
}

# Roles a clinic user may assign (super admin is platform-only, owner is unique per clinic).
ASSIGNABLE_ROLES = [Role.ADMIN, Role.DOCTOR, Role.RECEPTIONIST, Role.NURSE, Role.ACCOUNTANT]


def effective_permissions(role: str, extra: list[str] | None, revoked: list[str] | None) -> set[str]:
    try:
        base = set(ROLE_PERMISSIONS[Role(role)])
    except ValueError:
        base = set()
    base |= {p for p in (extra or []) if p in PERMISSIONS}
    # Owners & super admins cannot be locked out of their own clinic.
    if role not in (Role.OWNER.value, Role.SUPER_ADMIN.value):
        base -= set(revoked or [])
    return base
