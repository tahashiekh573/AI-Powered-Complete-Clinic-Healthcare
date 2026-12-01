"""Staff invitation helper shared by the Staff and Doctors modules."""
from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.deps import CurrentUser
from app.core.security import generate_token, hash_token
from app.models import AuthToken, User
from app.models.base import utcnow
from app.services.audit import activity, audit
from app.services.clinic import enforce_plan_limit
from app.services.messaging import send_system_email
from datetime import timedelta


def issue_invite(db: Session, cu: CurrentUser, user: User) -> dict:
    for t in db.execute(select(AuthToken).where(AuthToken.user_id == user.id, AuthToken.purpose == "invite",
                                                AuthToken.used_at.is_(None))).scalars():
        t.used_at = utcnow()
    raw = generate_token()
    db.add(AuthToken(user_id=user.id, purpose="invite", token_hash=hash_token(raw), expires_at=utcnow() + timedelta(days=7)))
    link = f"{settings.FRONTEND_URL.rstrip('/')}/accept-invite?token={raw}"
    clinic_name = cu.clinic.name if cu.clinic else "your clinic"
    body = (f"Hello {user.full_name},\n\n{cu.user.full_name} invited you to join {clinic_name} on Taha Clinic Management System.\n\n"
            f"Accept the invitation and set your password (link valid for 7 days):\n{link}\n\n— Taha Clinic Management System")
    delivery = send_system_email(user.email, f"You're invited to {clinic_name}", body)
    out = {"email_delivery": delivery}
    if delivery != "sent" and not settings.is_production:
        out["dev_link"] = link
    return out


def invite_user(db: Session, cu: CurrentUser, *, email: str, full_name: str, role: str, phone: str = "",
                job_title: str = "", department_id: int | None = None) -> tuple[User, dict]:
    email = email.lower().strip()
    if db.execute(select(User.id).where(User.email == email)).first():
        raise HTTPException(409, "A user with this email already exists.")
    enforce_plan_limit(db, cu.clinic_id, "staff")
    user = User(clinic_id=cu.clinic_id, email=email, full_name=full_name.strip(), role=role, phone=phone,
                job_title=job_title, department_id=department_id, status="invited", password_hash="")
    db.add(user)
    db.flush()
    mail = issue_invite(db, cu, user)
    audit(db, cu, "staff.invited", "user", user.id, {"role": role})
    activity(db, cu, "staff.invited", f"{full_name} invited as {role.replace('_', ' ')}", "user", user.id)
    return user, mail
