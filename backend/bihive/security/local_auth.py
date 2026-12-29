"""Local accounts for named administrators: Argon2id password, mandatory one-time code, lockout."""

import secrets
import time
from datetime import timedelta

import pyotp
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..audit import audit
from ..db import utcnow
from ..errors import Invalid, NotSignedIn
from ..models import LoginAttempt, UserAccount
from ..services.settings import get_setting
from .rbac import ADMIN
from .secrets import secret_store

MAX_FAILURES = 5
WINDOW = timedelta(minutes=15)
_hasher = PasswordHasher()
_dummy_hash = _hasher.hash(secrets.token_urlsafe(16))
_FAILED = "The email, password or code is not correct, or the account is locked."


def enable_local_account(db: Session, user: UserAccount, password: str) -> dict:
    """Enables local sign-in for one administrator and returns the enrolment details, shown once."""
    if ADMIN not in {r.role_name for r in user.roles}:
        raise Invalid("Local sign-in is only for named Platform Admins")
    if len(password) < 14:
        raise Invalid("Use a password of at least 14 characters")
    secret = pyotp.random_base32()
    user.password_hash = _hasher.hash(password)
    user.totp_secret_ref = secret_store().put(f"totp-{user.id}", secret)
    user.totp_confirmed = False
    user.totp_last_step = 0
    user.local_enabled = True
    user.locked_until = None
    return {"secret": secret, "uri": pyotp.TOTP(secret).provisioning_uri(user.email, issuer_name="BIHive")}


def _password_ok(stored: str | None, password: str) -> bool:
    try:
        return _hasher.verify(stored or _dummy_hash, password) and stored is not None
    except (VerificationError, InvalidHashError):
        return False


def _code_step(user: UserAccount, code: str) -> int | None:
    """Returns the matching time step. A step can be used once, so a seen code cannot be replayed."""
    if not user.totp_secret_ref:
        return None
    totp = pyotp.TOTP(secret_store().get(user.totp_secret_ref))
    now = int(time.time())
    for offset in (0, -1, 1):
        step = now // 30 + offset
        if step > (user.totp_last_step or 0) and secrets.compare_digest(totp.at(step * 30), code.strip()):
            return step
    return None


def sign_in_locally(db: Session, email: str, password: str, code: str) -> UserAccount:
    email = email.strip().lower()
    user = db.scalar(select(UserAccount).where(func.lower(UserAccount.email) == email))
    now = utcnow()
    allowed = bool(
        user
        and get_setting(db, "local_login_enabled")
        and user.local_enabled
        and not user.disabled
        and not (user.locked_until and user.locked_until > now)
    )
    password_ok = _password_ok(user.password_hash if user else None, password)
    step = _code_step(user, code) if allowed and password_ok else None
    if allowed and password_ok and step is not None:
        user.totp_last_step = step
        user.totp_confirmed = True
        user.locked_until = None
        db.add(LoginAttempt(email=email, succeeded=True))
        return user

    db.add(LoginAttempt(email=email, succeeded=False))
    db.flush()
    failures = db.scalar(
        select(func.count())
        .select_from(LoginAttempt)
        .where(LoginAttempt.email == email, LoginAttempt.succeeded.is_(False), LoginAttempt.at > now - WINDOW)
    )
    audit(db, "sign_in.local", user=user, user_name=email, result="failure", detail={"failures": failures})
    if user and failures >= MAX_FAILURES and not (user.locked_until and user.locked_until > now):
        user.locked_until = now + WINDOW
        audit(db, "account.locked", user=user, object_type="user", object_id=user.id, object_name=email)
    db.commit()
    raise NotSignedIn(_FAILED)
