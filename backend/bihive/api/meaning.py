"""Glossary terms, KPIs and KRIs, and their approval."""

from datetime import timedelta
from typing import Literal

from fastapi import APIRouter, Depends, File, Request, Response, UploadFile
from pydantic import BaseModel, Field
from sqlalchemy import select

from ..ai.suggest import suggest_terms
from ..db import utcnow
from ..engine import formula
from ..engine.execute import latest_complete, pick_target, status_for
from ..errors import Forbidden, Invalid, NotFound
from ..models import (
    AlertState,
    AlertSubscription,
    Approval,
    Dataset,
    GlossaryTerm,
    Indicator,
    IndicatorTarget,
    UserAccount,
)
from ..services import definitions as d
from .common import Actor, ai_limit, check_version, current, find, once, page_list, refuse, require

router = APIRouter(tags=["Meaning"])
reader = require("glossary.view")
suggester = require("glossary.suggest")
definer = require("indicators.define")


class MappingIn(BaseModel):
    field_id: str
    preferred: bool = False


class TermIn(BaseModel):
    name: str = Field(max_length=200)
    kind: Literal["measure", "dimension"] = "measure"
    definition: str = Field(max_length=4000)
    domain: str = Field(max_length=100)
    owner_id: str | None = None
    synonyms: list[str] = Field(default_factory=list, max_length=30)
    examples: str = ""
    aggregation: str | None = None
    unit: str = ""
    parent_slug: str | None = None
    mappings: list[MappingIn] | None = None


class TargetIn(BaseModel):
    target: float
    critical: float
    dimension: str | None = None
    dimension_value: str | None = None
    valid_from: str | None = Field(default=None, pattern=r"^\d{4}-\d\d-\d\d$")
    valid_to: str | None = Field(default=None, pattern=r"^\d{4}-\d\d-\d\d$")


class IndicatorIn(BaseModel):
    kind: Literal["KPI", "KRI"]
    name: str = Field(max_length=200)
    description: str = ""
    domain: str = ""
    formula: str = Field(max_length=2000)
    unit: str
    direction: str
    grain: str = "month"
    breakdowns: list[str] = Field(default_factory=list, max_length=8)
    owner_id: str | None = None
    risk_category: str = ""
    risk_appetite: str = ""
    escalation_contact_id: str | None = None
    linked_kpis: list[str] = Field(default_factory=list)
    targets: list[TargetIn] = Field(default_factory=list, max_length=50)


class SuggestIn(BaseModel):
    dataset_id: str
    field_ids: list[str] = Field(default_factory=list)
    domain: str = Field(min_length=1, max_length=100)


class Decision(BaseModel):
    approve: bool
    note: str = ""


class PreviewIn(BaseModel):
    indicator: IndicatorIn
    known_value: float | None = None


class Mute(BaseModel):
    days: int = Field(ge=0, le=365)


def _own_or_steward(actor: Actor, item) -> None:
    """Viewers and authors may work on their own suggestions. Stewards may work on every term."""
    if "glossary.edit" in actor.permissions:
        return
    if item.state == "draft" and item.created_by == actor.user.id:
        return
    raise Forbidden("Suggest a change as a new term, or ask a Data Steward")


# --- Terms ------------------------------------------------------------------


@router.get("/terms")
def terms(q: str = "", state: str = "", domain: str = "", kind: str = "", cursor: str | None = None, limit: int = 200, actor: Actor = Depends(reader)):
    names = d.field_names(actor.db)
    found = [
        d.term_out(t, names) for t in d.search_terms(actor.db, q)
        if (not state or t.state == state) and (not domain or t.domain == domain) and (not kind or t.kind == kind)
    ]  # fmt: skip
    return page_list(found, cursor, min(max(limit, 1), 200))


@router.post("/terms", status_code=201)
def create_term(body: TermIn, request: Request, actor: Actor = Depends(suggester)):
    def make():
        values = body.model_dump(exclude={"mappings"})
        values["owner_id"] = values["owner_id"] or actor.user.id
        warnings = d.duplicates(actor.db, body.name, body.synonyms, body.domain)
        term = d.save_term(actor.db, values, [m.model_dump() for m in body.mappings or []])
        actor.audit("term.create", object_type="term", object_id=term.id, object_name=term.name)
        return {**d.term_out(term, d.field_names(actor.db)), "duplicates": warnings}

    return once(request, actor, make)


@router.get("/terms/export")
def export_terms(format: Literal["csv", "xlsx", "json"] = "xlsx", template: bool = False, actor: Actor = Depends(reader)):
    content = d.export_terms(actor.db, format, template)
    name = "glossary-template" if template else "glossary"
    if not template:
        actor.audit("term.export", object_type="glossary", detail={"format": format})
    return Response(content, media_type=d.SHEET_TYPES[format], headers={"Content-Disposition": f'attachment; filename="{name}.{format}"'})


def _term_importer(request: Request, actor: Actor = Depends(current)) -> Actor:
    if not actor.permissions & {"glossary.edit", "platform.manage"}:
        refuse(actor.db, actor, request, "glossary.edit")
    return actor


@router.post("/terms/import")
async def import_terms(file: UploadFile = File(), save: bool = False, actor: Actor = Depends(_term_importer)):
    """Shows row errors first. With save=true, correct rows become drafts and faulty rows are left out."""
    rows = d.read_import(actor.db, file.filename or "", await file.read(5_000_001))
    created = 0
    if save:
        for row in rows:
            if not row["errors"]:
                d.save_term(actor.db, row["values"], [], source="import")
                created += 1
        actor.audit("term.import", object_type="glossary", object_name=file.filename or "", detail={"created": created, "skipped": len(rows) - created})
    return {"rows": rows, "created": created}


@router.post("/terms/suggestions", status_code=201, dependencies=[Depends(ai_limit)])
def suggestions(body: SuggestIn, actor: Actor = Depends(require("glossary.edit"))):
    dataset = find(actor.db, Dataset, body.dataset_id)
    if not dataset.selected:
        raise NotFound()
    created = suggest_terms(actor.query("definitions"), dataset, body.field_ids, body.domain, actor.user)
    actor.audit("term.suggest", object_type="dataset", object_id=dataset.id, object_name=dataset.label, detail={"drafts": len(created)})
    names = d.field_names(actor.db)
    return {"items": [d.term_out(t, names) for t in created]}


@router.get("/terms/{key}")
def term(key: str, actor: Actor = Depends(reader)):
    item = d.current(actor.db, "term", key)
    names = d.field_names(actor.db)
    newest = actor.db.scalar(select(GlossaryTerm).where(GlossaryTerm.key == key).order_by(GlossaryTerm.version.desc()))
    return {
        **d.term_out(item, names), "pending": d.term_out(newest, names) if newest.id != item.id else None,
        "versions": d.versions(actor.db, "term", key), "used_by": d.where_used(actor.db, item.slug),
    }  # fmt: skip


@router.put("/terms/{key}")
def update_term(key: str, body: TermIn, request: Request, actor: Actor = Depends(suggester)):
    newest = actor.db.scalar(select(GlossaryTerm).where(GlossaryTerm.key == key).order_by(GlossaryTerm.version.desc()))
    if not newest:
        raise NotFound()
    _own_or_steward(actor, newest)
    check_version(request, newest)
    mappings = None if body.mappings is None else [m.model_dump() for m in body.mappings]
    values = body.model_dump(exclude={"mappings"})
    values["owner_id"] = values["owner_id"] or newest.owner_id
    item = d.save_term(actor.db, values, mappings, key)
    actor.audit("term.update", object_type="term", object_id=item.id, object_name=item.name, detail={"version": item.version})
    warnings = d.duplicates(actor.db, body.name, body.synonyms, body.domain, key)
    return {**d.term_out(item, d.field_names(actor.db)), "duplicates": warnings}


def _newest(actor: Actor, kind: str, key: str):
    model = d.MODELS[kind]
    item = actor.db.scalar(select(model).where(model.key == key).order_by(model.version.desc()))
    if not item:
        raise NotFound()
    return item


@router.post("/terms/{key}/submit")
def submit_term(key: str, actor: Actor = Depends(suggester)):
    item = _newest(actor, "term", key)
    _own_or_steward(actor, item)
    d.submit(actor.db, "term", item, actor.user)
    return {"state": item.state}


@router.post("/terms/{key}/withdraw")
def withdraw_term(key: str, actor: Actor = Depends(suggester)):
    d.withdraw(actor.db, "term", _newest(actor, "term", key), actor.user)
    return {"state": "draft"}


@router.post("/terms/{key}/restore/{version}")
def restore_term(key: str, version: int, actor: Actor = Depends(require("glossary.edit"))):
    item = d.restore(actor.db, "term", key, version)
    actor.audit("term.restore", object_type="term", object_id=item.id, object_name=item.name, detail={"from_version": version})
    return d.term_out(item, d.field_names(actor.db))


@router.delete("/terms/{key}", status_code=204)
def delete_term(key: str, actor: Actor = Depends(suggester)):
    """Deletes a draft, or retires an approved term that nothing uses."""
    item = _newest(actor, "term", key)
    _own_or_steward(actor, item)
    _remove(actor, "term", item)


def _remove(actor: Actor, kind: str, item) -> None:
    if item.state == "draft":
        actor.audit(f"{kind}.delete", object_type=kind, object_id=item.id, object_name=item.name)
        actor.db.delete(item)
        return
    if item.state != "approved":
        raise Invalid("Withdraw this item from review first")
    usage = d.where_used(actor.db, item.slug)
    names = [u["name"] for group in usage.values() for u in group]
    if names:
        raise Invalid("This is still used by: " + ", ".join(sorted(set(names))[:10]))
    item.state = "retired"
    actor.audit(f"{kind}.retire", object_type=kind, object_id=item.id, object_name=item.name)


# --- Approvals --------------------------------------------------------------


@router.get("/approvals")
def approvals(actor: Actor = Depends(reader)):
    people = {u.id: u.display_name for u in actor.db.scalars(select(UserAccount))}
    items = []
    for row in actor.db.scalars(select(Approval).where(Approval.status == "pending").order_by(Approval.created_at)):
        item = actor.db.get(d.MODELS[row.object_type], row.object_id)
        history = d.versions(actor.db, row.object_type, item.key)
        entry = next(v for v in history if v["id"] == item.id)
        own = actor.user.id in (row.requested_by, item.created_by, item.edited_by)
        shown = d.term_out(item, d.field_names(actor.db)) if row.object_type == "term" else d.indicator_out(actor.db, item)
        items.append({
            "id": row.id, "type": row.object_type, "title": row.title, "requested_by": people.get(row.requested_by, ""),
            "requested_at": row.created_at, "own": own, "can_decide": "definitions.approve" in actor.permissions and not own,
            "changes": entry["changes"], "item": shown,
        })  # fmt: skip
    return {"items": items}


@router.post("/approvals/{item_id}/decision")
def decision(item_id: str, body: Decision, actor: Actor = Depends(require("definitions.approve"))):
    row = find(actor.db, Approval, item_id)
    d.decide(actor.db, row, actor.user, body.approve, body.note)
    return {"status": row.status}


# --- KPIs and KRIs ----------------------------------------------------------


@router.get("/indicators")
def indicators(kind: str = "", state: str = "", actor: Actor = Depends(reader)):
    """Newest version of each indicator, with its latest status as this person may see it."""
    newest: dict[str, Indicator] = {}
    approved: dict[str, Indicator] = {}
    for item in actor.db.scalars(select(Indicator).order_by(Indicator.version)):
        newest[item.key] = item
        if item.state == "approved":
            approved[item.key] = item
    ctx = actor.query("indicator list")
    people = {u.id: u.display_name for u in actor.db.scalars(select(UserAccount))}
    names = {s: t.name for s, t in ctx.catalog.terms.items()}
    states = {s.indicator_key: s for s in actor.db.scalars(select(AlertState).where(AlertState.scope == f"{ctx.policy.signature[:40]}|="))}
    found = []
    for key, item in newest.items():
        shown = approved.get(key, item)
        if (kind and shown.kind != kind) or (state and shown.state != state) or shown.state == "retired":
            continue
        if shown.state != "approved" and "indicators.define" not in actor.permissions:
            continue
        latest = states.get(key)
        found.append({
            **d.indicator_out(actor.db, shown, names), "owner": people.get(shown.owner_id, ""),
            "pending_version": item.version if item.id != shown.id else None, "pending_state": item.state if item.id != shown.id else None,
            "status": latest.status if latest else "none", "value": latest.value if latest else None, "period": latest.period if latest else None,
        })  # fmt: skip
    found.sort(key=lambda i: (i["kind"], i["name"]))
    return {"items": found}


@router.post("/indicators", status_code=201)
def create_indicator(body: IndicatorIn, request: Request, actor: Actor = Depends(definer)):
    def make():
        values, targets = _split(body, actor)
        item = d.save_indicator(actor.db, values, targets)
        actor.audit("indicator.create", object_type="indicator", object_id=item.id, object_name=item.name)
        return d.indicator_out(actor.db, item)

    return once(request, actor, make)


def _split(body: IndicatorIn, actor: Actor) -> tuple[dict, list[dict]]:
    values = body.model_dump(exclude={"targets"})
    values["owner_id"] = values["owner_id"] or actor.user.id
    return values, [t.model_dump() for t in body.targets]


@router.post("/indicators/preview")
def preview(body: PreviewIn, actor: Actor = Depends(definer)):
    """Runs an unsaved formula on real data: the last 12 periods, the query, and a check of a known value."""
    values, targets = _split(body.indicator, actor)
    d.validate_indicator(actor.db, {**values, "risk_category": values["risk_category"] or "-", "escalation_contact_id": values["escalation_contact_id"] or "-"}, targets if targets or values["kind"] == "KPI" else [{"target": 0, "critical": 0}])
    draft = Indicator(
        key="preview", slug="preview_indicator", version=0, state="draft",
        **{n: values[n] for n in ("kind", "name", "description", "formula", "unit", "direction", "grain")},
    )  # fmt: skip
    draft.targets = [IndicatorTarget(**t) for t in targets]
    from ..engine.resolve import Catalog

    ctx = actor.query("indicator preview", catalog=Catalog(actor.db, [draft]))
    # The draft must never be written while queries are logged.
    with actor.db.no_autoflush:
        result = latest_complete(ctx, draft, 12)
    from datetime import date

    for row in result["rows"]:
        day = date.fromisoformat(row[draft.grain])
        row["status"] = status_for(row[draft.slug], pick_target(draft, day), draft.direction)
    last = result["rows"][-1][draft.slug] if result["rows"] else None
    check = None
    if body.known_value is not None and last is not None:
        difference = last - body.known_value
        tolerance = 0.0005 if draft.unit == "percent" else max(0.005, abs(last) * 0.0005)
        check = {"value": last, "difference": difference, "matches": abs(difference) <= tolerance + 1e-12}
    return {**result, "latest": last, "check": check}


@router.get("/indicators/{key}")
def indicator(key: str, actor: Actor = Depends(reader)):
    item = d.current(actor.db, "indicator", key)
    if item.state != "approved" and "indicators.define" not in actor.permissions:
        raise NotFound()
    newest = _newest(actor, "indicator", key)
    follow = actor.db.get(AlertSubscription, (actor.user.id, key))
    return {
        **d.indicator_out(actor.db, item), "pending": d.indicator_out(actor.db, newest) if newest.id != item.id else None,
        "versions": d.versions(actor.db, "indicator", key), "used_by": d.where_used(actor.db, item.slug),
        "following": follow is not None or actor.user.id in (item.owner_id, item.escalation_contact_id),
        "muted_until": follow.muted_until if follow else None, "terms": formula.terms(formula.parse(item.formula)),
    }  # fmt: skip


@router.put("/indicators/{key}")
def update_indicator(key: str, body: IndicatorIn, request: Request, actor: Actor = Depends(definer)):
    check_version(request, _newest(actor, "indicator", key))
    values, targets = _split(body, actor)
    item = d.save_indicator(actor.db, values, targets, key)
    actor.audit("indicator.update", object_type="indicator", object_id=item.id, object_name=item.name, detail={"version": item.version})
    return d.indicator_out(actor.db, item)


@router.post("/indicators/{key}/submit")
def submit_indicator(key: str, actor: Actor = Depends(definer)):
    item = _newest(actor, "indicator", key)
    d.submit(actor.db, "indicator", item, actor.user)
    return {"state": item.state}


@router.post("/indicators/{key}/withdraw")
def withdraw_indicator(key: str, actor: Actor = Depends(definer)):
    d.withdraw(actor.db, "indicator", _newest(actor, "indicator", key), actor.user)
    return {"state": "draft"}


@router.post("/indicators/{key}/restore/{version}")
def restore_indicator(key: str, version: int, actor: Actor = Depends(definer)):
    item = d.restore(actor.db, "indicator", key, version)
    actor.audit("indicator.restore", object_type="indicator", object_id=item.id, object_name=item.name, detail={"from_version": version})
    return d.indicator_out(actor.db, item)


@router.delete("/indicators/{key}", status_code=204)
def delete_indicator(key: str, actor: Actor = Depends(definer)):
    item = _newest(actor, "indicator", key)
    if actor.user.id not in (item.created_by, item.owner_id) and "definitions.approve" not in actor.permissions:
        raise Forbidden("Only the author, the owner or a Data Steward can remove this")
    _remove(actor, "indicator", item)


@router.put("/indicators/{key}/alert")
def follow(key: str, body: Mute, actor: Actor = Depends(reader)):
    """Follows an indicator. `days` above zero mutes its alerts for that long."""
    d.current(actor.db, "indicator", key)
    row = actor.db.get(AlertSubscription, (actor.user.id, key))
    if not row:
        row = AlertSubscription(user_id=actor.user.id, indicator_key=key)
        actor.db.add(row)
    row.muted_until = utcnow() + timedelta(days=body.days) if body.days else None
    return {"muted_until": row.muted_until}


@router.delete("/indicators/{key}/alert", status_code=204)
def unfollow(key: str, actor: Actor = Depends(reader)):
    row = actor.db.get(AlertSubscription, (actor.user.id, key))
    if row:
        actor.db.delete(row)


@router.get("/people")
def people(actor: Actor = Depends(reader)):
    """Names for owner, contact and sharing lists."""
    rows = actor.db.scalars(select(UserAccount).where(UserAccount.disabled.is_(False)).order_by(UserAccount.display_name))
    return {"items": [{"id": u.id, "name": u.display_name, "job_title": u.job_title} for u in rows]}
