"""Audit trail + activity feed helpers. Never pass clinical content or secrets in `details`."""
from sqlalchemy.orm import Session

from app.core.deps import CurrentUser
from app.models import ActivityLog, AuditLog, Notification, User


def audit(
    db: Session,
    cu: CurrentUser | None,
    action: str,
    entity_type: str = "",
    entity_id: int | None = None,
    details: dict | None = None,
    clinic_id: int | None = None,
    user_id: int | None = None,
    ip: str = "",
    user_agent: str = "",
) -> None:
    db.add(
        AuditLog(
            clinic_id=clinic_id if clinic_id is not None else (cu.user.clinic_id if cu else None),
            user_id=user_id if user_id is not None else (cu.user.id if cu else None),
            action=action,
            entity_type=entity_type,
            entity_id=entity_id,
            ip_address=ip or (cu.ip if cu else ""),
            user_agent=user_agent or (cu.user_agent if cu else ""),
            details=details or {},
        )
    )


def activity(db: Session, cu: CurrentUser, action: str, message: str, entity_type: str = "", entity_id: int | None = None) -> None:
    db.add(
        ActivityLog(
            clinic_id=cu.clinic_id, user_id=cu.user.id, action=action, message=message,
            entity_type=entity_type, entity_id=entity_id,
        )
    )


def notify_user(db: Session, clinic_id: int, user_id: int, title: str, body: str = "", category: str = "general", link: str = "") -> None:
    db.add(Notification(clinic_id=clinic_id, user_id=user_id, title=title, body=body, category=category, link=link))


def notify_roles(db: Session, clinic_id: int, roles: list[str], title: str, body: str = "", category: str = "general", link: str = "", exclude_user_id: int | None = None) -> None:
    users = db.query(User).filter(User.clinic_id == clinic_id, User.role.in_(roles), User.status == "active").all()
    for u in users:
        if u.id != exclude_user_id:
            notify_user(db, clinic_id, u.id, title, body, category, link)
