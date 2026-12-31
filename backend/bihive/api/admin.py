"""Users, groups, roles, access policies, settings, AI use and logs."""

import csv
import io
from datetime import UTC, date, datetime, time, timedelta
from typing import Literal

from fastapi import APIRouter, Depends, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy import delete, func, select, update

from ..ai.provider import BUILT_IN, model_configured, month_usage
from ..ai.recommend import acceptance_rate
from ..engine.resolve import Catalog
from ..errors import Conflict, Invalid, NotFound
from ..exports.build import safe_text
from ..jobs import enqueue
from ..models import (
    AccessPolicy,
    AiCall,
    AuditEvent,
    Dashboard,
    GroupMember,
    Indicator,
    Job,
    QueryLog,
    Schedule,
    SystemEvent,
    UserAccount,
    UserGroup,
    UserRole,
)
from ..models import Field as FieldRow
from ..security.local_auth import enable_local_account
from ..security.rbac import ADMIN, MATRIX, ROLES
from ..security.sessions import end_user_sessions
from ..services.settings import all_settings, update_settings
from .common import Actor, check_version, find, page_log, require

router = APIRouter(tags=["Administration"])
admin = require("platform.manage")
auditor = require("logs.read")


# --- Users and groups -------------------------------------------------------


class UserIn(BaseModel):
    email: str = Field(pattern=r"^[^@\s]+@[^@\s]+\.[^@\s]+$", max_length=320)
    display_name: str = Field(min_length=1, max_length=200)
    job_title: str = ""
    roles: list[str] = Field(default_factory=list)
    group_ids: list[str] = Field(default_factory=list)
    attributes: dict[str, str | list[str]] = Field(default_factory=dict)


class LocalAccount(BaseModel):
    password: str


class Handover(BaseModel):
    to_user_id: str


class GroupIn(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    description: str = ""
    entra_group_id: str | None = None
    mapped_role: str | None = None
    member_ids: list[str] = Field(default_factory=list)


def _user(db, row: UserAccount) -> dict:
    names = ("id", "email", "display_name", "job_title", "attributes", "disabled", "last_sign_in_at", "local_enabled", "row_version")
    groups = db.scalars(select(GroupMember.group_id).where(GroupMember.user_id == row.id))
    roles = [{"name": r.role_name, "origin": r.origin} for r in row.roles]
    return {**{n: getattr(row, n) for n in names}, "roles": roles, "group_ids": list(groups), "linked": bool(row.entra_object_id)}


@router.get("/users")
def users(q: str = "", actor: Actor = Depends(admin)):
    text = q.strip().lower()
    rows = actor.db.scalars(select(UserAccount).order_by(UserAccount.display_name))
    return {"items": [_user(actor.db, u) for u in rows if text in f"{u.display_name} {u.email}".lower()]}


def _keep_one_admin(db, user: UserAccount, roles: set[str], disabled: bool) -> None:
    if ADMIN in roles and not disabled:
        return
    others = db.scalar(
        select(func.count()).select_from(UserRole).join(UserAccount)
        .where(UserRole.role_name == ADMIN, UserAccount.disabled.is_(False), UserAccount.id != user.id)
    )  # fmt: skip
    if not others and ADMIN in {r.role_name for r in user.roles}:
        raise Conflict("The last Platform Admin cannot be removed")


def _set_roles(db, user: UserAccount, wanted: list[str]) -> None:
    if set(wanted) - set(ROLES):
        raise Invalid("Unknown role", field="roles")
    entra = {r.role_name for r in user.roles if r.origin == "entra"}
    _keep_one_admin(db, user, set(wanted) | entra, user.disabled)
    for row in list(user.roles):
        if row.origin == "direct" and row.role_name not in wanted:
            user.roles.remove(row)
    present = {r.role_name for r in user.roles}
    user.roles.extend(UserRole(role_name=name, origin="direct") for name in dict.fromkeys(wanted) if name not in present)


def _set_groups(db, user: UserAccount, group_ids: list[str]) -> None:
    db.execute(delete(GroupMember).where(GroupMember.user_id == user.id))
    for group_id in dict.fromkeys(group_ids):
        find(db, UserGroup, group_id)
        db.add(GroupMember(group_id=group_id, user_id=user.id))


@router.post("/users", status_code=201)
def create_user(body: UserIn, actor: Actor = Depends(admin)):
    if actor.db.scalar(select(UserAccount).where(func.lower(UserAccount.email) == body.email.lower())):
        raise Conflict("A user with this address exists", field="email")
    row = UserAccount(email=body.email.lower(), display_name=body.display_name, job_title=body.job_title, attributes=body.attributes)
    actor.db.add(row)
    actor.db.flush()
    _set_roles(actor.db, row, body.roles)
    _set_groups(actor.db, row, body.group_ids)
    actor.audit("user.create", object_type="user", object_id=row.id, object_name=row.email, detail={"roles": body.roles, "attributes": body.attributes})
    actor.db.flush()
    return _user(actor.db, row)


@router.put("/users/{item_id}")
def update_user(item_id: str, body: UserIn, request: Request, actor: Actor = Depends(admin)):
    row = find(actor.db, UserAccount, item_id)
    check_version(request, row)
    before = {"roles": sorted(r.role_name for r in row.roles), "attributes": row.attributes, "groups": _user(actor.db, row)["group_ids"]}
    row.display_name, row.job_title, row.attributes = body.display_name, body.job_title, body.attributes
    _set_roles(actor.db, row, body.roles)
    _set_groups(actor.db, row, body.group_ids)
    after = {"roles": sorted(r.role_name for r in row.roles), "attributes": row.attributes, "groups": body.group_ids}
    actor.audit("user.update", object_type="user", object_id=row.id, object_name=row.email, detail={"old": before, "new": after})
    actor.db.flush()
    return _user(actor.db, row)


@router.post("/users/{item_id}/disable")
def disable_user(item_id: str, actor: Actor = Depends(admin)):
    row = find(actor.db, UserAccount, item_id)
    if row.id == actor.real_user.id:
        raise Conflict("You cannot disable your own account")
    _keep_one_admin(actor.db, row, set(), True)
    row.disabled = True
    end_user_sessions(actor.db, row.id)
    actor.audit("user.disable", object_type="user", object_id=row.id, object_name=row.email)
    owned = actor.db.scalar(select(func.count()).select_from(Dashboard).where(Dashboard.owner_id == row.id))
    return {"disabled": True, "owned_dashboards": owned}


@router.post("/users/{item_id}/enable")
def enable_user(item_id: str, actor: Actor = Depends(admin)):
    row = find(actor.db, UserAccount, item_id)
    row.disabled = False
    actor.audit("user.enable", object_type="user", object_id=row.id, object_name=row.email)
    return {"disabled": False}


@router.post("/users/{item_id}/handover")
def handover(item_id: str, body: Handover, actor: Actor = Depends(admin)):
    """Gives someone's dashboards, indicators and schedules to another person."""
    row, target = find(actor.db, UserAccount, item_id), find(actor.db, UserAccount, body.to_user_id)
    if target.disabled:
        raise Invalid("Choose an active user")
    moved = {}
    for name, model in (("dashboards", Dashboard), ("indicators", Indicator), ("schedules", Schedule)):
        moved[name] = actor.db.execute(update(model).where(model.owner_id == row.id).values(owner_id=target.id)).rowcount
    actor.audit("user.handover", object_type="user", object_id=row.id, object_name=row.email, detail={"to": target.email, "moved": moved})
    return moved


@router.post("/users/{item_id}/local-account")
def local_account(item_id: str, body: LocalAccount, actor: Actor = Depends(admin)):
    row = find(actor.db, UserAccount, item_id)
    result = enable_local_account(actor.db, row, body.password)
    end_user_sessions(actor.db, row.id) if row.id != actor.real_user.id else None
    actor.audit("user.local_account", object_type="user", object_id=row.id, object_name=row.email)
    return result


@router.delete("/users/{item_id}/local-account", status_code=204)
def remove_local_account(item_id: str, actor: Actor = Depends(admin)):
    row = find(actor.db, UserAccount, item_id)
    row.local_enabled, row.password_hash = False, None
    actor.audit("user.local_account_removed", object_type="user", object_id=row.id, object_name=row.email)


@router.get("/groups")
def groups(actor: Actor = Depends(admin)):
    members: dict[str, list[str]] = {}
    for row in actor.db.scalars(select(GroupMember)):
        members.setdefault(row.group_id, []).append(row.user_id)
    names = ("id", "name", "description", "entra_group_id", "mapped_role", "row_version")
    rows = actor.db.scalars(select(UserGroup).order_by(UserGroup.name))
    return {"items": [{**{n: getattr(g, n) for n in names}, "member_ids": members.get(g.id, [])} for g in rows]}


def _save_group(actor: Actor, row: UserGroup, body: GroupIn) -> dict:
    if body.mapped_role and body.mapped_role not in ROLES:
        raise Invalid("Unknown role", field="mapped_role")
    if body.mapped_role and not body.entra_group_id:
        raise Invalid("Add the Entra group ID to map a role", field="entra_group_id")
    row.name, row.description = body.name, body.description
    row.entra_group_id, row.mapped_role = body.entra_group_id or None, body.mapped_role or None
    actor.db.add(row)
    actor.db.flush()
    actor.db.execute(delete(GroupMember).where(GroupMember.group_id == row.id))
    for user_id in dict.fromkeys(body.member_ids):
        find(actor.db, UserAccount, user_id)
        actor.db.add(GroupMember(group_id=row.id, user_id=user_id))
    return {"id": row.id}


@router.post("/groups", status_code=201)
def create_group(body: GroupIn, actor: Actor = Depends(admin)):
    if actor.db.scalar(select(UserGroup).where(UserGroup.name == body.name)):
        raise Conflict("A group with this name exists", field="name")
    result = _save_group(actor, UserGroup(name=body.name), body)
    actor.audit("group.create", object_type="group", object_id=result["id"], object_name=body.name, detail=body.model_dump())
    return result


@router.put("/groups/{item_id}")
def update_group(item_id: str, body: GroupIn, request: Request, actor: Actor = Depends(admin)):
    row = find(actor.db, UserGroup, item_id)
    check_version(request, row)
    result = _save_group(actor, row, body)
    actor.audit("group.update", object_type="group", object_id=row.id, object_name=row.name, detail=body.model_dump())
    return result


@router.delete("/groups/{item_id}", status_code=204)
def delete_group(item_id: str, actor: Actor = Depends(admin)):
    row = find(actor.db, UserGroup, item_id)
    if actor.db.scalar(select(AccessPolicy).where(AccessPolicy.subject_type == "group", AccessPolicy.subject_id == row.id)):
        raise Conflict("An access policy uses this group. Change the policy first.")
    actor.audit("group.delete", object_type="group", object_id=row.id, object_name=row.name)
    actor.db.delete(row)


@router.get("/roles")
def roles(actor: Actor = Depends(admin)):
    counts = dict(actor.db.execute(select(UserRole.role_name, func.count()).group_by(UserRole.role_name)).all())
    return {"items": [{"name": n, "description": text, "users": counts.get(n, 0), "permissions": sorted(p for p, r in MATRIX.items() if n in r)} for n, text in ROLES.items()], "permissions": sorted(MATRIX)}


# --- Access policies --------------------------------------------------------


class PolicyIn(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    kind: Literal["row", "mask", "unmask"]
    subject_type: Literal["everyone", "user", "group"]
    subject_id: str | None = None
    dataset_ids: list[str] = Field(default_factory=list)
    condition: dict | None = None
    field_ids: list[str] = Field(default_factory=list)
    enabled: bool = True


def _check_policy(actor: Actor, body: PolicyIn) -> dict:
    values = body.model_dump()
    if body.subject_type == "everyone":
        values["subject_id"] = None
    else:
        find(actor.db, UserAccount if body.subject_type == "user" else UserGroup, body.subject_id or "")
    if body.kind != "row":
        known = set(actor.db.scalars(select(FieldRow.id).where(FieldRow.id.in_(body.field_ids))))
        if not body.field_ids or set(body.field_ids) - known:
            raise Invalid("Choose at least one field", field="field_ids")
        return {**values, "condition": None, "dataset_ids": []}
    condition, catalog = body.condition or {}, Catalog(actor.db)
    term = catalog.term(str(condition.get("term") or ""))
    if term.kind != "dimension":
        raise Invalid("Row rules use a breakdown such as plant", field="condition")
    if condition.get("op", "in") not in ("in", "not_in"):
        raise Invalid("Choose “is one of” or “is not one of”", field="condition")
    has_attribute, value = bool(condition.get("attribute")), condition.get("value")
    if has_attribute == bool(value):
        raise Invalid("Give values, or the name of a user attribute", field="condition")
    if has_attribute and condition.get("op", "in") != "in":
        raise Invalid("Attribute rules use “is one of”", field="condition")
    if not body.dataset_ids:
        raise Invalid("Choose at least one dataset", field="dataset_ids")
    for dataset_id in body.dataset_ids:
        dataset = catalog.datasets.get(dataset_id)
        if not dataset:
            raise Invalid("A dataset is not available", field="dataset_ids")
        if not catalog.field_for(term.slug, dataset):
            raise Invalid(f"{dataset.label} has no field for {term.name}, so this rule cannot limit it", field="dataset_ids")
    kept = {"term": term.slug, "op": condition.get("op", "in")}
    kept |= {"attribute": condition["attribute"]} if has_attribute else {"value": value if isinstance(value, list) else [value]}
    return {**values, "condition": kept, "field_ids": []}


@router.get("/policies")
def policies(actor: Actor = Depends(admin)):
    names = ("id", "name", "kind", "subject_type", "subject_id", "dataset_ids", "condition", "field_ids", "enabled", "row_version")
    subjects = {u.id: u.display_name for u in actor.db.scalars(select(UserAccount))} | {g.id: g.name for g in actor.db.scalars(select(UserGroup))}
    rows = actor.db.scalars(select(AccessPolicy).order_by(AccessPolicy.name))
    return {"items": [{**{n: getattr(p, n) for n in names}, "subject": subjects.get(p.subject_id, "Everyone")} for p in rows]}


@router.post("/policies", status_code=201)
def create_policy(body: PolicyIn, actor: Actor = Depends(admin)):
    row = AccessPolicy(**_check_policy(actor, body))
    actor.db.add(row)
    actor.db.flush()
    actor.audit("policy.create", object_type="policy", object_id=row.id, object_name=row.name, detail=body.model_dump())
    return {"id": row.id}


@router.put("/policies/{item_id}")
def update_policy(item_id: str, body: PolicyIn, request: Request, actor: Actor = Depends(admin)):
    row = find(actor.db, AccessPolicy, item_id)
    check_version(request, row)
    values = _check_policy(actor, body)
    before = {n: getattr(row, n) for n in values}
    for name, value in values.items():
        setattr(row, name, value)
    actor.audit("policy.update", object_type="policy", object_id=row.id, object_name=row.name, detail={"old": before, "new": values})
    return {"id": row.id}


@router.delete("/policies/{item_id}", status_code=204)
def delete_policy(item_id: str, actor: Actor = Depends(admin)):
    row = find(actor.db, AccessPolicy, item_id)
    actor.audit("policy.delete", object_type="policy", object_id=row.id, object_name=row.name, detail={"condition": row.condition, "fields": row.field_ids})
    actor.db.delete(row)


# --- Settings and AI use ----------------------------------------------------


@router.get("/settings")
def settings(actor: Actor = Depends(admin)):
    return all_settings(actor.db)


@router.patch("/settings")
def change_settings(body: dict, actor: Actor = Depends(admin)):
    applied = update_settings(actor.db, body)
    for name, values in applied.items():
        actor.audit("setting.update", object_type="setting", object_id=name, object_name=name, detail=values)
    if "ai_embedding_model" in applied:
        enqueue(actor.db, "reembed")
    actor.db.flush()
    return all_settings(actor.db)


def _window(period: str) -> tuple[datetime, datetime, datetime]:
    until = datetime.now(UTC)
    if period == "month":
        since = until.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    else:
        since = until - timedelta(days=int(period))
    return since, until, since - (until - since)


def _bucket(at: datetime, grain: str) -> str:
    day = at.astimezone(UTC).date()
    if grain == "week":
        day = day - timedelta(days=day.weekday())
    elif grain == "month":
        day = day.replace(day=1)
    return day.isoformat()


def _periods(since: datetime, until: datetime, grain: str) -> list[str]:
    found, cursor = [], since.astimezone(UTC).date()
    end = until.astimezone(UTC).date()
    if grain == "week":
        cursor = cursor - timedelta(days=cursor.weekday())
    elif grain == "month":
        cursor = cursor.replace(day=1)
    while cursor <= end:
        found.append(cursor.isoformat())
        if grain == "day":
            cursor += timedelta(days=1)
        elif grain == "week":
            cursor += timedelta(days=7)
        else:
            cursor = (cursor.replace(day=28) + timedelta(days=4)).replace(day=1)
    return found


def _totals(rows: list[AiCall]) -> dict:
    return {
        "calls": len(rows),
        "tokens_in": sum(row.tokens_in for row in rows),
        "tokens_out": sum(row.tokens_out for row in rows),
        "tokens": sum(row.tokens_in + row.tokens_out for row in rows),
        "cost_usd": round(sum(row.cost_usd for row in rows), 4),
    }


@router.get("/token-usage")
def token_usage(
    period: Literal["7", "30", "90", "month"] = "30",
    grain: Literal["day", "week", "month"] = "day",
    slice: Literal["feature", "model", "person", "outcome"] = "feature",
    feature: str = "",
    model: str = "",
    person: str = "",
    outcome: str = "",
    actor: Actor = Depends(require("logs.read")),
):
    """Token use and its trend, with the filters used by the Home dashboard."""
    since, until, previous_since = _window(period)
    chosen = {"feature": feature, "model": model, "person": person, "outcome": outcome}
    window = list(actor.db.scalars(select(AiCall).where(AiCall.at >= previous_since, AiCall.at <= until)))
    current = [row for row in window if since <= row.at <= until]
    earlier = [row for row in window if previous_since <= row.at < since]
    options = {
        "features": sorted({row.feature for row in current}),
        "models": sorted({row.model for row in current}),
        "people": sorted({row.user_name for row in current if row.user_name}),
        "outcomes": sorted({row.outcome for row in current}),
    }

    def keep(row: AiCall) -> bool:
        return all(not value or getattr(row, "user_name" if name == "person" else name) == value for name, value in chosen.items())

    current, earlier = [row for row in current if keep(row)], [row for row in earlier if keep(row)]
    periods = _periods(since, until, grain)
    trend: dict[tuple[str, str], dict] = {}
    breakdown: dict[str, dict] = {}
    for row in current:
        name = getattr(row, "user_name" if slice == "person" else slice) or "Not set"
        key = (_bucket(row.at, grain), name)
        point = trend.setdefault(key, {"period": key[0], "series": name, "calls": 0, "tokens_in": 0, "tokens_out": 0, "tokens": 0, "cost_usd": 0.0})
        point["calls"] += 1
        point["tokens_in"] += row.tokens_in
        point["tokens_out"] += row.tokens_out
        point["tokens"] += row.tokens_in + row.tokens_out
        point["cost_usd"] += row.cost_usd
        item = breakdown.setdefault(name, {"name": name, "calls": 0, "tokens_in": 0, "tokens_out": 0, "tokens": 0, "cost_usd": 0.0})
        item["calls"] += 1
        item["tokens_in"] += row.tokens_in
        item["tokens_out"] += row.tokens_out
        item["tokens"] += row.tokens_in + row.tokens_out
        item["cost_usd"] += row.cost_usd
    series = sorted({name for _, name in trend})
    filled = []
    for period_key in periods:
        for name in series or ["All"]:
            point = trend.get((period_key, name), {"period": period_key, "series": name, "calls": 0, "tokens_in": 0, "tokens_out": 0, "tokens": 0, "cost_usd": 0.0})
            point["cost_usd"] = round(point["cost_usd"], 4)
            filled.append(point)
    rows = sorted(breakdown.values(), key=lambda item: item["tokens"], reverse=True)
    for item in rows:
        item["cost_usd"] = round(item["cost_usd"], 4)
    return {
        "since": since, "until": until, "period": period, "grain": grain, "slice": slice, "filters": chosen, "options": options,
        "totals": _totals(current), "previous": _totals(earlier), "trend": filled, "breakdown": rows,
    }


@router.get("/ai-usage")
def ai_usage(actor: Actor = Depends(admin)):
    values = all_settings(actor.db)
    calls, cost = month_usage(actor.db)
    start = datetime.now(UTC).replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    grouped = actor.db.execute(
        select(AiCall.feature, func.count(), func.sum(AiCall.tokens_in + AiCall.tokens_out), func.sum(AiCall.cost_usd))
        .where(AiCall.at >= start).group_by(AiCall.feature)
    )  # fmt: skip
    return {
        "calls": calls, "cost_usd": cost, "budget_usd": values["ai_monthly_budget_usd"], "model": values["ai_model"] if model_configured(values) else "",
        "engine": values["ai_model"] if model_configured(values) else BUILT_IN, "acceptance_rate": acceptance_rate(actor.db),
        "features": [{"feature": f, "calls": n, "tokens": int(t or 0), "cost_usd": float(m or 0)} for f, n, t, m in grouped],
    }  # fmt: skip


# --- Logs -------------------------------------------------------------------

LOGS = {
    "audit": (AuditEvent, ("id", "at", "user_name", "action", "object_type", "object_id", "object_name", "result", "detail", "ip", "correlation_id")),
    "queries": (QueryLog, ("id", "at", "user_name", "purpose", "connection_name", "dataset_path", "statement", "duration_ms", "rows", "cached", "outcome", "correlation_id")),
    "ai": (AiCall, ("id", "at", "user_name", "feature", "model", "prompt_version", "tokens_in", "tokens_out", "cost_usd", "duration_ms", "outcome", "correlation_id")),
    "system": (SystemEvent, ("id", "at", "severity", "area", "message", "link", "detail", "correlation_id")),
}  # fmt: skip


def _conditions(kind: str, user: str, action: str, item: str, result: str, since: date | None, until: date | None) -> list:
    model, _ = LOGS[kind]
    found = []
    if since:
        found.append(model.at >= datetime.combine(since, time(), UTC))
    if until:
        found.append(model.at < datetime.combine(until + timedelta(days=1), time(), UTC))
    if user and hasattr(model, "user_name"):
        found.append(model.user_name.icontains(user, autoescape=True))
    if action:
        column = {"audit": AuditEvent.action, "queries": QueryLog.purpose, "ai": AiCall.feature, "system": SystemEvent.area}[kind]
        found.append(column.icontains(action, autoescape=True))
    if item:
        column = {"audit": AuditEvent.object_name, "queries": QueryLog.dataset_path, "ai": AiCall.model, "system": SystemEvent.message}[kind]
        found.append(column.icontains(item, autoescape=True))
    if result:
        column = {"audit": AuditEvent.result, "queries": QueryLog.outcome, "ai": AiCall.outcome, "system": SystemEvent.severity}[kind]
        found.append(column == result)
    return found


@router.get("/audit-events")
def audit_events(user: str = "", action: str = "", object: str = "", result: str = "", since: date | None = None, until: date | None = None, cursor: str | None = None, limit: int = 50, actor: Actor = Depends(auditor)):
    return _log_page("audit", actor, _conditions("audit", user, action, object, result, since, until), cursor, limit)


@router.get("/logs/{kind}")
def logs(kind: str, user: str = "", action: str = "", object: str = "", result: str = "", since: date | None = None, until: date | None = None, cursor: str | None = None, limit: int = 50, actor: Actor = Depends(auditor)):
    if kind not in LOGS:
        raise NotFound()
    return _log_page(kind, actor, _conditions(kind, user, action, object, result, since, until), cursor, limit)


def _log_page(kind: str, actor: Actor, conditions: list, cursor: str | None, limit: int) -> dict:
    model, names = LOGS[kind]
    return page_log(actor.db, model, conditions, cursor, min(max(limit, 1), 200), lambda r: {n: getattr(r, n) for n in names})


@router.get("/logs/{kind}/export")
def export_log(kind: str, user: str = "", action: str = "", object: str = "", result: str = "", since: date | None = None, until: date | None = None, actor: Actor = Depends(auditor)):
    """Exporting a log is itself logged."""
    if kind not in LOGS:
        raise NotFound()
    model, names = LOGS[kind]
    conditions = _conditions(kind, user, action, object, result, since, until)
    rows = actor.db.scalars(select(model).where(*conditions).order_by(model.at.desc()).limit(100_000))
    buffer = io.StringIO()
    writer = csv.writer(buffer)
    writer.writerow(names)
    count = 0
    for row in rows:
        writer.writerow([safe_text(getattr(row, n) if getattr(row, n) is not None else "") for n in names])
        count += 1
    filters = {"user": user, "action": action, "object": object, "result": result, "since": str(since or ""), "until": str(until or "")}
    actor.audit("log.export", object_type="log", object_name=kind, detail={"rows": count, "filters": filters})
    name = f"{kind}-log-{datetime.now():%Y%m%d-%H%M}.csv"
    return StreamingResponse(iter([buffer.getvalue()]), media_type="text/csv; charset=utf-8", headers={"Content-Disposition": f'attachment; filename="{name}"'})


@router.get("/jobs")
def jobs(actor: Actor = Depends(admin)):
    from ..jobs import LABELS

    names = ("id", "status", "attempts", "created_at", "started_at", "finished_at", "error", "correlation_id")
    rows = actor.db.scalars(select(Job).order_by(Job.created_at.desc()).limit(100))
    return {"items": [{**{n: getattr(j, n) for n in names}, "kind": LABELS.get(j.kind, j.kind)} for j in rows]}
