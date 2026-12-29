"""Sign-in, sign-out, the current person, notifications and search."""

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse, RedirectResponse
from pydantic import BaseModel
from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from ..audit import audit
from ..config import get_settings
from ..context import client_ip
from ..db import utcnow
from ..errors import Forbidden, NotFound, NotSignedIn
from ..models import Dashboard, GlossaryTerm, Indicator, Notification, UserAccount
from ..security import oidc
from ..security.local_auth import sign_in_locally
from ..security.sessions import COOKIE, end_session, start_session
from ..services.content import standing_rules, visible
from ..services.settings import all_settings, get_setting
from .common import Actor, current, find, get_db, limit_rate, require

router = APIRouter(tags=["Sign-in"])


class LocalSignIn(BaseModel):
    email: str
    password: str
    code: str


class DemoSignIn(BaseModel):
    user_id: str


class Preview(BaseModel):
    user_id: str | None = None


def _set_cookie(response, token: str):
    settings = get_settings()
    response.set_cookie(COOKIE, token, httponly=True, secure=settings.secure_cookies, samesite="lax", path="/", max_age=12 * 3600)
    return response


def _guard(request: Request) -> None:
    # A whole office can share one address, so company sign-in gets a much higher limit than passwords.
    company = request.method == "GET"
    allowance = get_settings().sign_in_limit_per_minute * (30 if company else 1)
    limit_rate(f"signin:{'company' if company else 'local'}:{client_ip.get()}", allowance)
    # Sign-in has no session yet, so cross-site posts are refused by origin instead of a token.
    origin = request.headers.get("Origin")
    if origin and request.method == "POST":
        allowed = {get_settings().public_url.rstrip("/"), f"{request.url.scheme}://{request.headers.get('host', '')}"}
        if get_settings().environment == "local":
            allowed |= {"http://localhost:5173", "http://127.0.0.1:5173"}
        if origin not in allowed:
            raise Forbidden("This sign-in request came from another site")


@router.get("/auth/options")
def options(db: Session = Depends(get_db, scope="function")):
    settings = get_settings()
    people = []
    if settings.demo_sign_in and settings.environment != "production":
        rows = db.scalars(select(UserAccount).where(UserAccount.disabled.is_(False)).order_by(UserAccount.created_at))
        people = [
            {"id": u.id, "name": u.display_name, "job_title": u.job_title, "roles": sorted(r.role_name for r in u.roles)}
            for u in rows if u.email.endswith("@example.com")
        ]  # fmt: skip
    return {"entra": oidc.is_configured(), "local": get_setting(db, "local_login_enabled"), "demo": people}


@router.get("/auth/login", dependencies=[Depends(_guard)])
def login():
    if not oidc.is_configured():
        raise NotFound("Company sign-in is not configured")
    address, cookie = oidc.begin()
    response = RedirectResponse(address)
    response.set_cookie(oidc.STATE_COOKIE, cookie, httponly=True, secure=get_settings().secure_cookies, samesite="lax", max_age=600)
    return response


@router.get("/auth/callback", dependencies=[Depends(_guard)])
def callback(request: Request, code: str = "", state: str = "", db: Session = Depends(get_db, scope="function")):
    try:
        claims = oidc.complete(code, state, request.cookies.get(oidc.STATE_COOKIE))
    except NotSignedIn as error:
        audit(db, "sign_in.entra", result="failure", detail={"reason": error.detail})
        return RedirectResponse("/login?problem=failed", 303)
    user = oidc.match_user(db, claims)
    if user is None or user.disabled:
        name = str(claims.get("preferred_username", ""))
        audit(db, "sign_in.entra", user_name=name, result="denied", detail={"reason": "not assigned"})
        return RedirectResponse("/login?problem=not-assigned", 303)
    audit(db, "sign_in.entra", user=user)
    response = _set_cookie(RedirectResponse("/", 303), start_session(db, user, "entra"))
    response.delete_cookie(oidc.STATE_COOKIE)
    return response


@router.post("/auth/local", dependencies=[Depends(_guard)])
def local(body: LocalSignIn, db: Session = Depends(get_db, scope="function")):
    user = sign_in_locally(db, body.email, body.password, body.code)
    audit(db, "sign_in.local", user=user)
    return _set_cookie(JSONResponse({"ok": True}), start_session(db, user, "local"))


@router.post("/auth/demo", dependencies=[Depends(_guard)])
def demo(body: DemoSignIn, db: Session = Depends(get_db, scope="function")):
    settings = get_settings()
    if not settings.demo_sign_in or settings.environment == "production":
        raise NotFound()
    user = find(db, UserAccount, body.user_id)
    if user.disabled or not user.email.endswith("@example.com"):
        raise NotSignedIn("This person cannot sign in")
    audit(db, "sign_in.demo", user=user)
    return _set_cookie(JSONResponse({"ok": True}), start_session(db, user, "demo"))


@router.post("/auth/logout")
def logout(request: Request, actor: Actor = Depends(current)):
    actor.audit("sign_out")
    end_session(actor.db, request.cookies.get(COOKIE))
    response = JSONResponse({"ok": True})
    response.delete_cookie(COOKIE, path="/")
    return response


@router.get("/me")
def me(actor: Actor = Depends(current)):
    settings = all_settings(actor.db)
    unread = actor.db.scalar(
        select(func.count()).select_from(Notification).where(Notification.user_id == actor.user.id, Notification.read_at.is_(None))
    )
    return {
        "id": actor.user.id, "name": actor.user.display_name, "email": actor.user.email, "job_title": actor.user.job_title,
        "roles": sorted(actor.roles), "permissions": sorted(actor.permissions), "csrf_token": actor.session.csrf_token,
        "preview": {"by": actor.real_user.display_name} if actor.previewing else None, "unread": unread,
        "can_export": "exports.create" in actor.permissions and bool(actor.roles & set(settings["export_roles"])),
        "rules": standing_rules(actor.db, actor.user),
        "settings": {k: settings[k] for k in ("timezone", "fiscal_year_start_month", "logo_text", "session_idle_minutes", "ai_enabled")},
        "sample_data": get_settings().sample_data, "ai_model": settings["ai_model"] if get_settings().foundry_endpoint else "",
    }  # fmt: skip


@router.post("/me/active")
def active(actor: Actor = Depends(current)):
    """Keeps the session open when the person answers the idle warning."""
    actor.session.last_seen_at = utcnow()
    return {"ok": True}


@router.post("/me/preview")
def preview(body: Preview, actor: Actor = Depends(current)):
    """An admin sees the platform as another person. Starting and ending are both logged."""
    from ..security.rbac import permissions_for

    if "platform.manage" not in permissions_for({r.role_name for r in actor.real_user.roles}):
        raise Forbidden()
    target = find(actor.db, UserAccount, body.user_id) if body.user_id else None
    shown = target or actor.user
    actor.audit("preview.start" if target else "preview.end", object_type="user", object_id=shown.id, object_name=shown.email)
    actor.session.preview_user_id = target.id if target else None
    return {"ok": True}


@router.get("/notifications")
def notifications(actor: Actor = Depends(current)):
    rows = actor.db.scalars(select(Notification).where(Notification.user_id == actor.user.id).order_by(Notification.created_at.desc()).limit(50))
    names = ("id", "kind", "title", "body", "link", "created_at", "read_at")
    return {"items": [{n: getattr(r, n) for n in names} for r in rows]}


@router.post("/notifications/read")
def read_notifications(actor: Actor = Depends(current)):
    actor.db.execute(update(Notification).where(Notification.user_id == actor.user.id, Notification.read_at.is_(None)).values(read_at=utcnow()))
    return {"ok": True}


@router.get("/search")
def search(q: str, actor: Actor = Depends(require("dashboards.view"))):
    text = q.strip()[:100]
    if len(text) < 2:
        return {"items": []}
    boards = actor.db.scalars(visible(actor.db, actor.user).where(Dashboard.name.icontains(text, autoescape=True)).limit(6))
    found = [{"type": "Dashboard", "name": b.name, "link": f"/dashboards/{b.id}"} for b in boards]
    for item in actor.db.scalars(select(Indicator).where(Indicator.state == "approved", Indicator.name.icontains(text, autoescape=True)).limit(6)):
        found.append({"type": item.kind, "name": item.name, "link": f"/indicators/{item.key}"})
    for term in actor.db.scalars(select(GlossaryTerm).where(GlossaryTerm.state == "approved")):
        if text.lower() in " ".join([term.name, *(term.synonyms or [])]).lower() and len(found) < 16:
            found.append({"type": "Term", "name": term.name, "link": f"/glossary?term={term.key}"})
    return {"items": found}
