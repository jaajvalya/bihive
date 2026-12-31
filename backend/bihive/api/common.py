"""Rules shared by all routes: who is calling, what they may do, paging, versions and repeated calls."""

import base64
import json
import secrets
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from datetime import datetime

from fastapi import Depends, Request
from fastapi.encoders import jsonable_encoder
from fastapi.responses import JSONResponse
from sqlalchemy import and_, or_, select
from sqlalchemy.orm import Session

from ..audit import audit
from ..config import get_settings
from ..context import correlation_id
from ..db import SessionLocal
from ..engine.cache import cache
from ..engine.execute import QueryContext
from ..errors import AppError, Forbidden, Invalid, NotFound, NotSignedIn, TooManyRequests, VersionMismatch
from ..models import IdempotencyKey, LoginSession, UserAccount
from ..security.rbac import permissions_for
from ..security.sessions import COOKIE, load_session

SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}
# Reads that use POST because they carry a plan. They stay available while previewing as someone else.
READ_POSTS = ("/api/v1/queries", "/api/v1/aura", "/api/v1/me/preview", "/api/v1/auth/logout", "/api/v1/me/active")


@dataclass
class Actor:
    db: Session
    user: UserAccount
    real_user: UserAccount
    session: LoginSession
    roles: set[str]
    permissions: set[str]

    @property
    def previewing(self) -> bool:
        return self.user.id != self.real_user.id

    def query(self, purpose: str = "dashboard", **options) -> QueryContext:
        return QueryContext(self.db, self.user, purpose=purpose, **options)

    def audit(self, action: str, **details) -> None:
        audit(self.db, action, user=self.real_user, **details)


def get_db() -> Iterator[Session]:
    db = SessionLocal()
    try:
        yield db
        db.commit()
    except AppError:
        # Refusals still leave their query-log and audit entries behind.
        db.rollback()
        raise
    except BaseException:
        db.rollback()
        raise
    finally:
        db.close()


def limit_rate(key: str, allowed: int) -> None:
    minute = datetime.now().strftime("%Y%m%d%H%M")
    if cache().increment(f"rate:{key}:{minute}", 60) > allowed:
        raise TooManyRequests()


def current(request: Request, db: Session = Depends(get_db, scope="function")) -> Actor:
    found = load_session(db, request.cookies.get(COOKIE), touch=request.headers.get("X-Background") != "1")
    if not found:
        raise NotSignedIn()
    session, real_user = found
    if request.method not in SAFE_METHODS:
        if not secrets.compare_digest(request.headers.get("X-CSRF-Token", ""), session.csrf_token):
            raise Forbidden("The page is out of date. Reload it and try again.")
    limit_rate(real_user.id, get_settings().rate_limit_per_minute)
    user = real_user
    if session.preview_user_id:
        user = db.get(UserAccount, session.preview_user_id) or real_user
        if user.id != real_user.id and request.method not in SAFE_METHODS and not request.url.path.startswith(READ_POSTS):
            raise Forbidden("You are previewing as another user, so nothing can be changed. End the preview first.")
    roles = {r.role_name for r in user.roles}
    db.info["user_id"] = real_user.id
    return Actor(db, user, real_user, session, roles, permissions_for(roles))


def refuse(db: Session, actor: Actor, request: Request, permission: str) -> None:
    db.rollback()
    audit(
        db, "access.denied", user=actor.real_user, object_type="route", object_name=f"{request.method} {request.url.path}",
        result="denied", detail={"permission": permission},
    )  # fmt: skip
    db.commit()
    raise Forbidden()


def require(permission: str) -> Callable[..., Actor]:
    """Dependency that refuses and logs calls outside the caller's role."""

    def check(request: Request, actor: Actor = Depends(current)) -> Actor:
        if permission not in actor.permissions:
            refuse(actor.db, actor, request, permission)
        return actor

    check.permission = permission
    return check


def ai_limit(actor: Actor = Depends(current)) -> None:
    limit_rate(f"ai:{actor.real_user.id}", get_settings().ai_rate_limit_per_minute)


def find(db: Session, model, item_id: str):
    try:
        item = db.get(model, item_id)
    except (ValueError, AttributeError, TypeError) as error:
        raise NotFound() from error
    except Exception as error:  # a malformed UUID on PostgreSQL
        db.rollback()
        raise NotFound() from error
    if item is None:
        raise NotFound()
    return item


def check_version(request: Request, item) -> None:
    sent = request.headers.get("If-Match", "").strip('W/" ')
    if not sent:
        raise Invalid("Send the version you read in the If-Match header")
    if sent != str(item.row_version):
        raise VersionMismatch()


def once(request: Request, actor: Actor, make: Callable[[], object], status: int = 201) -> JSONResponse:
    """Runs a create call. A repeated Idempotency-Key returns the first answer instead of a second item."""
    key = request.headers.get("Idempotency-Key", "")[:100]
    identity = (actor.real_user.id, key, request.url.path)
    if key:
        saved = actor.db.get(IdempotencyKey, identity)
        if saved:
            return JSONResponse(saved.response, saved.status_code, headers={"Idempotent-Replay": "true"})
    body = jsonable_encoder(make())
    if key:
        actor.db.add(IdempotencyKey(user_id=identity[0], key=key, path=identity[2], response=body, status_code=status))
    return JSONResponse(body, status)


def _decode(cursor: str | None):
    if not cursor:
        return None
    try:
        return json.loads(base64.urlsafe_b64decode(cursor.encode()))
    except ValueError as error:
        raise Invalid("The page cursor is not valid") from error


def _encode(value) -> str:
    return base64.urlsafe_b64encode(json.dumps(value).encode()).decode()


def page_list(items: list, cursor: str | None, limit: int) -> dict:
    start = _decode(cursor) or 0
    if not isinstance(start, int) or start < 0:
        raise Invalid("The page cursor is not valid")
    more = len(items) > start + limit
    return {"items": items[start : start + limit], "next_cursor": _encode(start + limit) if more else None, "total": len(items)}


def page_log(db: Session, model, conditions: list, cursor: str | None, limit: int, show: Callable) -> dict:
    """Newest first, by time and ID, so new entries never shift a page."""
    query = select(model).where(*conditions).order_by(model.at.desc(), model.id.desc()).limit(limit + 1)
    after = _decode(cursor)
    if after:
        moment = datetime.fromisoformat(after[0])
        query = query.where(or_(model.at < moment, and_(model.at == moment, model.id < after[1])))
    rows = list(db.scalars(query))
    last = rows[limit - 1] if len(rows) > limit else None
    return {"items": [show(r) for r in rows[:limit]], "next_cursor": _encode([last.at.isoformat(), last.id]) if last else None}


def problem(error: AppError) -> JSONResponse:
    body = {
        "type": f"https://bihive/errors/{error.code}", "title": error.title, "status": error.status, "detail": error.detail,
        "code": error.code, "correlation_id": correlation_id.get(), **error.extra,
    }  # fmt: skip
    return JSONResponse(jsonable_encoder(body), error.status, media_type="application/problem+json")
