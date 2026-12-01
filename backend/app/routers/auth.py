"""Authentication: registration, sign in/out, refresh, verification, password reset, invitations, profile."""
from datetime import timedelta

from fastapi import APIRouter, Depends, File, HTTPException, Request, Response, UploadFile, status
from fastapi.responses import FileResponse
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.database import get_db
from app.core.deps import ACCESS_COOKIE, REFRESH_COOKIE, CurrentUser, client_ip, get_current_user, get_scoped
from app.core.permissions import Role
from app.core.ratelimit import rate_limit
from app.core.security import (
    create_access_token, generate_token, hash_password, hash_token, validate_password_strength, verify_password,
)
from app.models import AuthToken, Clinic, Department, User, UserSession
from app.models.base import utcnow
from app.schemas.auth import (
    AcceptInviteIn, ChangePasswordIn, EmailIn, LoginIn, ProfileUpdateIn, RefreshIn, RegisterIn, ResetPasswordIn,
    SessionOut, TokenIn, user_out,
)
from app.services import storage
from app.services.audit import audit
from app.services.clinic import PLANS, clinic_settings, new_trial_subscription, subscription_state, unique_slug, usage
from app.services.messaging import ensure_default_templates, send_system_email

router = APIRouter(prefix="/auth", tags=["Authentication"])
profile_router = APIRouter(tags=["Profile"])

TOKEN_TTL = {"verify_email": timedelta(days=3), "reset_password": timedelta(hours=1), "invite": timedelta(days=7)}


# ---------------------------------------------------------------- helpers

def _issue_token(db: Session, user: User, purpose: str) -> str:
    # Invalidate older unused tokens of the same purpose.
    for t in db.execute(select(AuthToken).where(AuthToken.user_id == user.id, AuthToken.purpose == purpose,
                                                AuthToken.used_at.is_(None))).scalars():
        t.used_at = utcnow()
    raw = generate_token()
    db.add(AuthToken(user_id=user.id, purpose=purpose, token_hash=hash_token(raw), expires_at=utcnow() + TOKEN_TTL[purpose]))
    return raw


def _consume_token(db: Session, raw: str, purpose: str) -> User:
    tok = db.execute(select(AuthToken).where(AuthToken.token_hash == hash_token(raw), AuthToken.purpose == purpose)).scalar_one_or_none()
    if not tok or tok.used_at is not None or tok.expires_at < utcnow():
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "This link is invalid or has expired. Please request a new one.")
    tok.used_at = utcnow()
    user = db.get(User, tok.user_id)
    if not user:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "This link is invalid.")
    return user


def _email_with_link(to: str, subject: str, intro: str, path: str, token: str) -> dict:
    link = f"{settings.FRONTEND_URL.rstrip('/')}{path}?token={token}"
    body = f"{intro}\n\n{link}\n\nIf you did not request this, you can ignore this email.\n\n— Taha Clinic Management System"
    delivery = send_system_email(to, subject, body)
    out: dict = {"email_delivery": delivery}
    # Only outside production, and only when email is not deliverable, expose the link so the flow can be tested.
    if delivery != "sent" and not settings.is_production:
        out["dev_link"] = link
    return out


def _start_session(db: Session, user: User, request: Request, response: Response, remember: bool) -> dict:
    raw_refresh = generate_token(48)
    days = settings.REMEMBER_ME_DAYS if remember else settings.REFRESH_TOKEN_DAYS
    sess = UserSession(
        user_id=user.id, refresh_token_hash=hash_token(raw_refresh), remember_me=remember,
        ip_address=client_ip(request), user_agent=request.headers.get("user-agent", "")[:400],
        expires_at=utcnow() + timedelta(days=days),
    )
    db.add(sess)
    db.flush()
    access = create_access_token(user.id, user.clinic_id, sess.id)
    _set_cookies(response, access, raw_refresh, remember, days)
    return {"access_token": access, "refresh_token": raw_refresh, "token_type": "bearer",
            "expires_in": settings.ACCESS_TOKEN_MINUTES * 60}


def _set_cookies(response: Response, access: str, refresh: str, remember: bool, days: int) -> None:
    common = {"httponly": True, "secure": settings.COOKIE_SECURE, "samesite": "lax"}
    response.set_cookie(ACCESS_COOKIE, access, max_age=settings.ACCESS_TOKEN_MINUTES * 60, path="/", **common)
    response.set_cookie(REFRESH_COOKIE, refresh, max_age=days * 86400 if remember else None, path="/api/auth", **common)


def _clear_cookies(response: Response) -> None:
    response.delete_cookie(ACCESS_COOKIE, path="/")
    response.delete_cookie(REFRESH_COOKIE, path="/api/auth")


def me_payload(db: Session, user: User) -> dict:
    data = {"user": user_out(user), "clinic": None, "subscription": None}
    if user.clinic_id:
        clinic = db.get(Clinic, user.clinic_id)
        sub = subscription_state(db, clinic.id)
        cfg = clinic_settings(clinic)
        data["clinic"] = {
            "id": clinic.id, "name": clinic.name, "clinic_type": clinic.clinic_type, "timezone": clinic.timezone,
            "currency": clinic.currency, "is_demo": clinic.is_demo, "has_logo": bool(clinic.logo_path),
            "logo_url": f"/api/files/clinic-logo/{clinic.id}" if clinic.logo_path else None,
            "payment_methods": cfg["billing"]["payment_methods"], "tax_rate": cfg["billing"]["tax_rate"],
            "payment_instructions": cfg["billing"].get("payment_instructions", ""), "phone": clinic.phone,
            "ai_enabled": cfg["ai"]["enabled"], "session_timeout_minutes": cfg["security"]["session_timeout_minutes"],
        }
        if sub:
            data["subscription"] = {
                "plan": sub.plan, "plan_name": PLANS.get(sub.plan, {}).get("name", sub.plan), "status": sub.status,
                "trial_ends_at": sub.trial_ends_at, "current_period_end": sub.current_period_end,
                "usage": usage(db, clinic.id), "limits": PLANS.get(sub.plan, {}).get("limits", {}),
            }
    data["integrations"] = {"ai": settings.ai_configured, "email": settings.email_configured}
    data["app_env"] = settings.APP_ENV
    return data


# ---------------------------------------------------------------- registration & login

@router.post("/register", status_code=201, dependencies=[Depends(rate_limit("register", 5, 3600))])
def register(data: RegisterIn, request: Request, response: Response, db: Session = Depends(get_db)):
    if err := validate_password_strength(data.password):
        raise HTTPException(422, err)
    email = data.email.lower()
    if db.execute(select(User.id).where(User.email == email)).first():
        raise HTTPException(409, "An account with this email already exists. Try signing in or resetting your password.")
    clinic = Clinic(
        name=data.clinic_name, slug=unique_slug(db, data.clinic_name), clinic_type=data.clinic_type,
        email=email, phone=data.phone, address=data.address, timezone=data.timezone or "UTC",
        currency=(data.currency or "USD").upper(), settings={},
    )
    db.add(clinic)
    db.flush()
    db.add(new_trial_subscription(clinic.id))
    db.add(Department(clinic_id=clinic.id, name="General Medicine", description="Primary care and general consultations"))
    ensure_default_templates(db, clinic.id)
    owner = User(
        clinic_id=clinic.id, email=email, full_name=data.owner_name, phone=data.phone,
        password_hash=hash_password(data.password), role=Role.OWNER.value, status="active",
        job_title="Clinic Owner", password_changed_at=utcnow(),
    )
    db.add(owner)
    try:
        db.flush()
    except IntegrityError:
        db.rollback()
        raise HTTPException(409, "An account with this email already exists.")
    token = _issue_token(db, owner, "verify_email")
    tokens = _start_session(db, owner, request, response, remember=False)
    owner.last_login_at, owner.last_login_ip = utcnow(), client_ip(request)
    audit(db, None, "clinic.registered", "clinic", clinic.id, clinic_id=clinic.id, user_id=owner.id,
          ip=client_ip(request))
    db.commit()
    mail = _email_with_link(email, "Verify your email — Taha Clinic Management System",
                            f"Welcome to Taha Clinic Management System, {owner.full_name}! Please verify your email:",
                            "/verify-email", token)
    return {**me_payload(db, owner), **tokens, "verification": mail}


@router.post("/login", dependencies=[Depends(rate_limit("login", 10, 60))])
def login(data: LoginIn, request: Request, response: Response, db: Session = Depends(get_db)):
    email = data.email.lower()
    user = db.execute(select(User).where(User.email == email)).scalar_one_or_none()
    generic = HTTPException(401, "Incorrect email or password.")
    if not user:
        verify_password(data.password, "$2b$12$" + "x" * 53)  # equalize timing
        raise generic
    if user.locked_until and user.locked_until > utcnow():
        mins = int((user.locked_until - utcnow()).total_seconds() // 60) + 1
        raise HTTPException(423, f"Too many failed attempts. Your account is locked for {mins} more minute(s), or reset your password.")
    if not verify_password(data.password, user.password_hash):
        user.failed_login_count = (user.failed_login_count or 0) + 1
        if user.failed_login_count >= settings.LOGIN_MAX_ATTEMPTS:
            user.locked_until = utcnow() + timedelta(minutes=settings.LOGIN_LOCKOUT_MINUTES)
            user.failed_login_count = 0
            audit(db, None, "auth.account_locked", "user", user.id, clinic_id=user.clinic_id, user_id=user.id, ip=client_ip(request))
        audit(db, None, "auth.login_failed", "user", user.id, clinic_id=user.clinic_id, user_id=user.id, ip=client_ip(request))
        db.commit()
        raise generic
    if user.status == "invited":
        raise HTTPException(403, "Please accept your invitation email to activate your account first.")
    if user.status != "active":
        raise HTTPException(403, "Your account has been deactivated. Contact your clinic administrator.")
    if user.clinic_id:
        clinic = db.get(Clinic, user.clinic_id)
        if not clinic or not clinic.is_active:
            raise HTTPException(403, "This clinic account is suspended. Contact support.")
    if settings.REQUIRE_EMAIL_VERIFICATION and not user.email_verified:
        raise HTTPException(403, "Please verify your email address before signing in.")
    user.failed_login_count, user.locked_until = 0, None
    previous_login = {"at": user.last_login_at, "ip": user.last_login_ip}
    user.last_login_at, user.last_login_ip = utcnow(), client_ip(request)
    tokens = _start_session(db, user, request, response, data.remember_me)
    audit(db, None, "auth.login", "user", user.id, clinic_id=user.clinic_id, user_id=user.id,
          ip=client_ip(request), user_agent=request.headers.get("user-agent", "")[:400])
    db.commit()
    return {**me_payload(db, user), **tokens, "previous_login": previous_login}


@router.post("/refresh", dependencies=[Depends(rate_limit("refresh", 60, 60))])
def refresh(request: Request, response: Response, data: RefreshIn | None = None, db: Session = Depends(get_db)):
    raw = (data.refresh_token if data else None) or request.cookies.get(REFRESH_COOKIE)
    if not raw:
        raise HTTPException(401, "Session expired. Please sign in again.")
    sess = db.execute(select(UserSession).where(UserSession.refresh_token_hash == hash_token(raw))).scalar_one_or_none()
    if not sess or sess.revoked_at or sess.expires_at < utcnow():
        _clear_cookies(response)
        raise HTTPException(401, "Session expired. Please sign in again.")
    user = db.get(User, sess.user_id)
    if not user or user.status != "active":
        raise HTTPException(401, "Session expired. Please sign in again.")
    # Rotate the refresh token on every use.
    new_raw = generate_token(48)
    sess.refresh_token_hash = hash_token(new_raw)
    sess.last_used_at = utcnow()
    access = create_access_token(user.id, user.clinic_id, sess.id)
    days = settings.REMEMBER_ME_DAYS if sess.remember_me else settings.REFRESH_TOKEN_DAYS
    _set_cookies(response, access, new_raw, sess.remember_me, days)
    db.commit()
    return {"access_token": access, "refresh_token": new_raw, "token_type": "bearer",
            "expires_in": settings.ACCESS_TOKEN_MINUTES * 60}


@router.post("/logout")
def logout(response: Response, cu: CurrentUser = Depends(get_current_user), db: Session = Depends(get_db)):
    sess = db.get(UserSession, cu.session_id)
    if sess:
        sess.revoked_at = utcnow()
    audit(db, cu, "auth.logout", "user", cu.id)
    db.commit()
    _clear_cookies(response)
    return {"message": "Signed out."}


@router.post("/logout-all")
def logout_all(response: Response, cu: CurrentUser = Depends(get_current_user), db: Session = Depends(get_db)):
    for s in db.execute(select(UserSession).where(UserSession.user_id == cu.id, UserSession.revoked_at.is_(None))).scalars():
        s.revoked_at = utcnow()
    audit(db, cu, "auth.logout_all", "user", cu.id)
    db.commit()
    _clear_cookies(response)
    return {"message": "Signed out of all devices."}


@router.get("/me")
def me(cu: CurrentUser = Depends(get_current_user), db: Session = Depends(get_db)):
    return me_payload(db, cu.user)


@router.get("/session")
def session_status(request: Request, db: Session = Depends(get_db)):
    """Always 200: lets the web app check sign-in state without logging 401 errors for anonymous visitors.
    `can_refresh` tells the client that an expired access token can be renewed with the refresh cookie."""
    try:
        cu = get_current_user(request, db)
    except HTTPException:
        return {"authenticated": False, "can_refresh": REFRESH_COOKIE in request.cookies}
    return {"authenticated": True, **me_payload(db, cu.user)}


@router.get("/sessions", response_model=list[SessionOut])
def sessions(cu: CurrentUser = Depends(get_current_user), db: Session = Depends(get_db)):
    rows = db.execute(select(UserSession).where(UserSession.user_id == cu.id, UserSession.revoked_at.is_(None),
                                                UserSession.expires_at > utcnow()).order_by(UserSession.last_used_at.desc())).scalars()
    return [SessionOut.model_validate({**s.__dict__, "current": s.id == cu.session_id}) for s in rows]


@router.delete("/sessions/{session_id}")
def revoke_session(session_id: int, cu: CurrentUser = Depends(get_current_user), db: Session = Depends(get_db)):
    s = db.get(UserSession, session_id)
    if not s or s.user_id != cu.id:
        raise HTTPException(404, "Session not found.")
    s.revoked_at = utcnow()
    db.commit()
    return {"message": "Session revoked."}


# ---------------------------------------------------------------- verification & passwords

@router.post("/verify-email")
def verify_email(data: TokenIn, db: Session = Depends(get_db)):
    user = _consume_token(db, data.token, "verify_email")
    user.email_verified = True
    audit(db, None, "auth.email_verified", "user", user.id, clinic_id=user.clinic_id, user_id=user.id)
    db.commit()
    return {"message": "Your email has been verified."}


@router.post("/resend-verification", dependencies=[Depends(rate_limit("resend", 3, 600))])
def resend_verification(cu: CurrentUser = Depends(get_current_user), db: Session = Depends(get_db)):
    if cu.user.email_verified:
        return {"message": "Your email is already verified."}
    token = _issue_token(db, cu.user, "verify_email")
    db.commit()
    mail = _email_with_link(cu.user.email, "Verify your email — Taha Clinic Management System",
                            "Please verify your email address:", "/verify-email", token)
    msg = "Verification email sent." if mail["email_delivery"] == "sent" else \
        "Email delivery is not configured on this server, so the verification email could not be sent."
    return {"message": msg, **mail}


@router.post("/forgot-password", dependencies=[Depends(rate_limit("forgot", 5, 900))])
def forgot_password(data: EmailIn, db: Session = Depends(get_db)):
    generic = {"message": "If an account exists for that email, a password reset link has been sent."}
    user = db.execute(select(User).where(User.email == data.email.lower())).scalar_one_or_none()
    if not user or user.status not in ("active",):
        return generic
    token = _issue_token(db, user, "reset_password")
    audit(db, None, "auth.password_reset_requested", "user", user.id, clinic_id=user.clinic_id, user_id=user.id)
    db.commit()
    mail = _email_with_link(user.email, "Reset your password — Taha Clinic Management System",
                            "We received a request to reset your password. This link expires in 1 hour:",
                            "/reset-password", token)
    out = dict(generic)
    if "dev_link" in mail:  # non-production only, when SMTP is not configured
        out.update(mail)
    elif mail["email_delivery"] != "sent":
        out["email_delivery"] = mail["email_delivery"]
    return out


@router.post("/reset-password", dependencies=[Depends(rate_limit("reset", 10, 900))])
def reset_password(data: ResetPasswordIn, db: Session = Depends(get_db)):
    if err := validate_password_strength(data.password):
        raise HTTPException(422, err)
    user = _consume_token(db, data.token, "reset_password")
    user.password_hash = hash_password(data.password)
    user.password_changed_at = utcnow()
    user.failed_login_count, user.locked_until = 0, None
    user.email_verified = True  # they proved control of the mailbox
    for s in db.execute(select(UserSession).where(UserSession.user_id == user.id, UserSession.revoked_at.is_(None))).scalars():
        s.revoked_at = utcnow()
    audit(db, None, "auth.password_reset", "user", user.id, clinic_id=user.clinic_id, user_id=user.id)
    db.commit()
    return {"message": "Your password has been reset. You can now sign in."}


@router.post("/change-password")
def change_password(data: ChangePasswordIn, cu: CurrentUser = Depends(get_current_user), db: Session = Depends(get_db)):
    if not verify_password(data.current_password, cu.user.password_hash):
        raise HTTPException(400, "Your current password is incorrect.")
    min_len = clinic_settings(cu.clinic)["security"]["password_min_length"] if cu.clinic else 8
    if err := validate_password_strength(data.new_password, min_len):
        raise HTTPException(422, err)
    if verify_password(data.new_password, cu.user.password_hash):
        raise HTTPException(422, "The new password must be different from the current one.")
    cu.user.password_hash = hash_password(data.new_password)
    cu.user.password_changed_at = utcnow()
    # Sign out other sessions.
    for s in db.execute(select(UserSession).where(UserSession.user_id == cu.id, UserSession.revoked_at.is_(None),
                                                  UserSession.id != cu.session_id)).scalars():
        s.revoked_at = utcnow()
    audit(db, cu, "auth.password_changed", "user", cu.id)
    db.commit()
    return {"message": "Password changed. Other devices have been signed out."}


# ---------------------------------------------------------------- invitations

@router.get("/invite/{token}")
def invite_info(token: str, db: Session = Depends(get_db)):
    tok = db.execute(select(AuthToken).where(AuthToken.token_hash == hash_token(token), AuthToken.purpose == "invite")).scalar_one_or_none()
    if not tok or tok.used_at or tok.expires_at < utcnow():
        raise HTTPException(400, "This invitation is invalid or has expired. Ask your administrator to resend it.")
    user = db.get(User, tok.user_id)
    clinic = db.get(Clinic, user.clinic_id) if user and user.clinic_id else None
    return {"email": user.email, "full_name": user.full_name, "role": user.role, "clinic_name": clinic.name if clinic else ""}


@router.post("/accept-invite", dependencies=[Depends(rate_limit("invite", 10, 900))])
def accept_invite(data: AcceptInviteIn, request: Request, response: Response, db: Session = Depends(get_db)):
    if err := validate_password_strength(data.password):
        raise HTTPException(422, err)
    user = _consume_token(db, data.token, "invite")
    if user.status not in ("invited", "active"):
        raise HTTPException(400, "This account is no longer active.")
    if data.full_name:
        user.full_name = data.full_name.strip()
    user.password_hash = hash_password(data.password)
    user.password_changed_at = utcnow()
    user.status, user.email_verified = "active", True
    user.last_login_at, user.last_login_ip = utcnow(), client_ip(request)
    tokens = _start_session(db, user, request, response, remember=False)
    audit(db, None, "staff.invite_accepted", "user", user.id, clinic_id=user.clinic_id, user_id=user.id, ip=client_ip(request))
    db.commit()
    return {**me_payload(db, user), **tokens}


# ---------------------------------------------------------------- profile

@profile_router.put("/profile")
def update_profile(data: ProfileUpdateIn, cu: CurrentUser = Depends(get_current_user), db: Session = Depends(get_db)):
    u = cu.user
    u.full_name, u.phone, u.job_title = data.full_name.strip(), data.phone.strip(), data.job_title.strip()
    if data.preferences is not None:
        allowed = {k: v for k, v in data.preferences.items() if k in ("theme", "sidebar_collapsed", "dashboard_range", "language")}
        u.preferences = {**(u.preferences or {}), **allowed}
    audit(db, cu, "profile.updated", "user", u.id)
    db.commit()
    return user_out(u)


@profile_router.post("/profile/avatar")
async def upload_avatar(file: UploadFile = File(...), cu: CurrentUser = Depends(get_current_user), db: Session = Depends(get_db)):
    rel, _, _ = await storage.save_upload(file, f"{cu.user.clinic_id or 'platform'}/avatars", storage.IMAGE_TYPES)
    storage.delete(cu.user.avatar_path)
    cu.user.avatar_path = rel
    db.commit()
    return user_out(cu.user)


@profile_router.delete("/profile/avatar")
def delete_avatar(cu: CurrentUser = Depends(get_current_user), db: Session = Depends(get_db)):
    storage.delete(cu.user.avatar_path)
    cu.user.avatar_path = None
    db.commit()
    return user_out(cu.user)


@profile_router.get("/files/avatar/{user_id}")
def get_avatar(user_id: int, cu: CurrentUser = Depends(get_current_user), db: Session = Depends(get_db)):
    if user_id == cu.id:
        u = cu.user
    else:
        u = get_scoped(db, User, user_id, cu, "User")
    if not u.avatar_path:
        raise HTTPException(404, "No avatar.")
    return FileResponse(storage.resolve(u.avatar_path), headers={"Cache-Control": "private, max-age=300"})
