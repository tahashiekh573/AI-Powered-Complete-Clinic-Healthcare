"""Password hashing, JWT handling and secure token helpers."""
import hashlib
import re
import secrets
from datetime import datetime, timedelta, timezone

import bcrypt
import jwt

from app.core.config import settings

ALGORITHM = "HS256"


def hash_password(password: str) -> str:
    # bcrypt only uses the first 72 bytes; pre-hash longer inputs deterministically.
    pw = password.encode("utf-8")
    if len(pw) > 72:
        pw = hashlib.sha256(pw).hexdigest().encode()
    return bcrypt.hashpw(pw, bcrypt.gensalt(rounds=12)).decode()


def verify_password(password: str, hashed: str) -> bool:
    if not hashed:
        return False
    pw = password.encode("utf-8")
    if len(pw) > 72:
        pw = hashlib.sha256(pw).hexdigest().encode()
    try:
        return bcrypt.checkpw(pw, hashed.encode())
    except ValueError:
        return False


PASSWORD_RULES = "at least 8 characters, including a letter and a number"


def validate_password_strength(password: str, min_length: int = 8) -> str | None:
    """Return an error message if the password is too weak, else None."""
    if len(password) < min_length:
        return f"Password must be at least {min_length} characters long."
    if not re.search(r"[A-Za-z]", password) or not re.search(r"\d", password):
        return "Password must contain at least one letter and one number."
    if len(password) > 128:
        return "Password must be at most 128 characters."
    return None


def create_access_token(user_id: int, clinic_id: int | None, session_id: int) -> str:
    now = datetime.now(timezone.utc)
    payload = {
        "sub": str(user_id),
        "cid": clinic_id,
        "sid": session_id,
        "iat": now,
        "exp": now + timedelta(minutes=settings.ACCESS_TOKEN_MINUTES),
        "type": "access",
    }
    return jwt.encode(payload, settings.SECRET_KEY, algorithm=ALGORITHM)


def decode_access_token(token: str) -> dict | None:
    try:
        payload = jwt.decode(token, settings.SECRET_KEY, algorithms=[ALGORITHM])
    except jwt.PyJWTError:
        return None
    if payload.get("type") != "access":
        return None
    return payload


def generate_token(nbytes: int = 32) -> str:
    return secrets.token_urlsafe(nbytes)


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


PATIENT_TOKEN_DAYS = 7


def create_patient_token(account_id: int, version: int, days: int = PATIENT_TOKEN_DAYS) -> str:
    """Portal token for a patient account. A separate `type` means it can never be used as a staff token."""
    now = datetime.now(timezone.utc)
    payload = {"sub": str(account_id), "ver": version, "iat": now, "exp": now + timedelta(days=days), "type": "patient"}
    return jwt.encode(payload, settings.SECRET_KEY, algorithm=ALGORITHM)


def decode_patient_token(token: str) -> dict | None:
    try:
        payload = jwt.decode(token, settings.SECRET_KEY, algorithms=[ALGORITHM])
    except jwt.PyJWTError:
        return None
    return payload if payload.get("type") == "patient" else None
