"""Microsoft Entra ID sign-in: OpenID Connect authorisation code flow with PKCE."""

import base64
import hashlib
import secrets
import time
from urllib.parse import urlencode

import httpx
from cryptography.fernet import Fernet, InvalidToken
from joserfc import jwt
from joserfc.jwk import KeySet
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..config import get_settings
from ..errors import NotSignedIn
from ..models import GroupMember, UserAccount, UserGroup, UserRole
from .secrets import secret_store

STATE_COOKIE = "bihive_signin"
_state_key = Fernet(Fernet.generate_key())
_metadata: dict = {}


def is_configured() -> bool:
    settings = get_settings()
    return bool(settings.entra_tenant_id and settings.entra_client_id)


def _state_box() -> Fernet:
    """All replicas must share the key, so it is derived from the client secret when one exists."""
    try:
        secret = secret_store().get(get_settings().entra_client_secret_name)
    except Exception:
        return _state_key
    return Fernet(base64.urlsafe_b64encode(hashlib.sha256(b"bihive-state:" + secret.encode()).digest()))


def _discovery() -> dict:
    if not _metadata or _metadata["at"] < time.time() - 3600:
        base = f"https://login.microsoftonline.com/{get_settings().entra_tenant_id}/v2.0"
        document = httpx.get(f"{base}/.well-known/openid-configuration", timeout=10).raise_for_status().json()
        keys = httpx.get(document["jwks_uri"], timeout=10).raise_for_status().json()
        _metadata.update(at=time.time(), document=document, keys=KeySet.import_key_set(keys))
    return _metadata


def _redirect_uri() -> str:
    return get_settings().public_url.rstrip("/") + "/api/v1/auth/callback"


def begin() -> tuple[str, str]:
    """Returns the Entra address and the encrypted value for the short-lived state cookie."""
    state, nonce, verifier = (secrets.token_urlsafe(32) for _ in range(3))
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    query = urlencode(
        {
            "client_id": get_settings().entra_client_id,
            "response_type": "code",
            "redirect_uri": _redirect_uri(),
            "scope": "openid profile email",
            "state": state,
            "nonce": nonce,
            "code_challenge": challenge,
            "code_challenge_method": "S256",
        }
    )
    cookie = _state_box().encrypt(f"{state}|{nonce}|{verifier}".encode()).decode()
    return f"{_discovery()['document']['authorization_endpoint']}?{query}", cookie


def complete(code: str, state: str, cookie: str | None) -> dict:
    """Exchanges the code and returns verified claims."""
    try:
        expected, nonce, verifier = _state_box().decrypt((cookie or "").encode(), ttl=600).decode().split("|")
    except (InvalidToken, ValueError) as error:
        raise NotSignedIn("The sign-in attempt expired. Try again.") from error
    if not secrets.compare_digest(expected, state):
        raise NotSignedIn("The sign-in attempt could not be verified. Try again.")
    settings = get_settings()
    metadata = _discovery()
    reply = httpx.post(
        metadata["document"]["token_endpoint"],
        data={
            "grant_type": "authorization_code",
            "client_id": settings.entra_client_id,
            "client_secret": secret_store().get(settings.entra_client_secret_name),
            "code": code,
            "redirect_uri": _redirect_uri(),
            "code_verifier": verifier,
        },
        timeout=15,
    )
    if reply.status_code != 200:
        raise NotSignedIn("Microsoft Entra ID did not accept the sign-in. Try again.")
    claims = jwt.decode(reply.json()["id_token"], metadata["keys"], algorithms=["RS256"]).claims
    now = time.time()
    valid = (
        claims.get("aud") == settings.entra_client_id
        and claims.get("iss") == metadata["document"]["issuer"]
        and claims.get("tid") == settings.entra_tenant_id
        and claims.get("exp", 0) > now - 60
        and claims.get("nbf", 0) < now + 60
        and secrets.compare_digest(str(claims.get("nonce", "")), nonce)
    )
    if not valid:
        raise NotSignedIn("The sign-in response could not be verified. Try again.")
    return claims


def match_user(db: Session, claims: dict) -> UserAccount | None:
    """Finds the assigned user and refreshes roles that come from mapped Entra groups."""
    object_id = claims.get("oid", "")
    email = str(claims.get("preferred_username") or claims.get("email") or "").lower()
    group_ids = claims.get("groups") or []
    groups = list(db.scalars(select(UserGroup).where(UserGroup.entra_group_id.in_(group_ids)))) if group_ids else []
    mapped_roles = {g.mapped_role for g in groups if g.mapped_role}

    user = db.scalar(select(UserAccount).where(UserAccount.entra_object_id == object_id)) if object_id else None
    if user is None and email:
        # An invited user has no object ID until the first sign-in links it.
        user = db.scalar(
            select(UserAccount).where(func.lower(UserAccount.email) == email, UserAccount.entra_object_id.is_(None))
        )
    if user is None:
        if not mapped_roles:
            return None
        user = UserAccount(email=email, display_name=claims.get("name") or email, attributes={})
        db.add(user)
        db.flush()
    user.entra_object_id = object_id or user.entra_object_id

    direct = {r.role_name for r in user.roles if r.origin == "direct"}
    user.roles[:] = [r for r in user.roles if r.origin == "direct"]
    db.flush()
    user.roles.extend(UserRole(role_name=name, origin="entra") for name in mapped_roles - direct)

    synced = {g.id for g in db.scalars(select(UserGroup).where(UserGroup.entra_group_id.is_not(None)))}
    current = {g.id for g in groups}
    for member in db.scalars(select(GroupMember).where(GroupMember.user_id == user.id)):
        if member.group_id in synced - current:
            db.delete(member)
        current.discard(member.group_id)
    db.add_all(GroupMember(group_id=group_id, user_id=user.id) for group_id in current)
    return user if user.roles else None
