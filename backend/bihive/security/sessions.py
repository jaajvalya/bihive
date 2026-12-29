"""Server-side sessions. The browser holds only an opaque, HTTP-only cookie."""

import hashlib
import secrets
from datetime import timedelta

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from ..context import client_ip
from ..db import utcnow
from ..models import LoginSession, UserAccount
from ..services.settings import get_setting

COOKIE = "bihive_session"


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def start_session(db: Session, user: UserAccount, method: str) -> str:
    token = secrets.token_urlsafe(32)
    db.add(
        LoginSession(
            token_hash=_hash(token),
            csrf_token=secrets.token_urlsafe(24),
            user_id=user.id,
            method=method,
            ip=client_ip.get(),
        )
    )
    user.last_sign_in_at = utcnow()
    return token


def load_session(db: Session, token: str | None, *, touch: bool = True) -> tuple[LoginSession, UserAccount] | None:
    if not token:
        return None
    record = db.scalar(select(LoginSession).where(LoginSession.token_hash == _hash(token)))
    if not record:
        return None
    now = utcnow()
    idle = timedelta(minutes=get_setting(db, "session_idle_minutes"))
    absolute = timedelta(hours=get_setting(db, "session_absolute_hours"))
    user = db.get(UserAccount, record.user_id)
    if user is None or user.disabled or now - record.last_seen_at > idle or now - record.created_at > absolute:
        db.delete(record)
        db.commit()
        return None
    # A write on every request would be wasteful, so activity is recorded at most once a minute.
    if touch and now - record.last_seen_at > timedelta(minutes=1):
        record.last_seen_at = now
        db.commit()
    return record, user


def end_session(db: Session, token: str | None) -> None:
    if token:
        db.execute(delete(LoginSession).where(LoginSession.token_hash == _hash(token)))


def end_user_sessions(db: Session, user_id: str) -> None:
    db.execute(delete(LoginSession).where(LoginSession.user_id == user_id))
