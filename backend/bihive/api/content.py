"""Queries, dashboards, recommendations, instructions, ad hoc reports, schedules and exports."""

from datetime import date, datetime
from typing import Literal
from zoneinfo import available_timezones

from fastapi import APIRouter, Depends, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy import delete, func, select

from ..ai import insights
from ..ai.adhoc import ReportForm, read_request, title_for
from ..ai.aura import answer as aura_answer
from ..ai.instructions import interpret
from ..ai.recommend import recommend
from ..db import utcnow
from ..engine.execute import filter_choices, pick_target, run_card, run_plan, run_rows
from ..engine.plan import Period, QueryPlan
from ..errors import AppError, Conflict, Forbidden, Invalid, NotFound
from ..exports.build import FORMATS, ensure_can_export, pin_versions
from ..jobs import enqueue
from ..models import (
    Dashboard,
    DashboardShare,
    DashboardVersion,
    Dataset,
    ExportJob,
    Favourite,
    Instruction,
    Recommendation,
    ReportRequest,
    SavedView,
    Schedule,
    StandingInstruction,
    UserAccount,
    UserGroup,
)
from ..services import content as c
from ..services.changes import BLOCKED, Changes
from ..services.generate import tiles_for_indicators
from ..services.schedules import next_run
from ..services.settings import all_settings, get_setting
from ..storage import storage
from .common import Actor, ai_limit, check_version, current, find, limit_rate, once, page_list, require

router = APIRouter(tags=["Content"])
viewer = require("dashboards.view")
author = require("dashboards.create")


# --- Queries ----------------------------------------------------------------


class QueryIn(BaseModel):
    plan: QueryPlan
    chart: str = "table"
    refresh: bool = False


@router.post("/queries")
def query(body: QueryIn, actor: Actor = Depends(viewer)):
    ctx = actor.query("dashboard", refresh=body.refresh)
    try:
        if body.chart == "card":
            return run_card(ctx, body.plan)
        result = run_plan(ctx, body.plan)
    except AppError:
        actor.db.commit()  # keeps the query-log entry of a refused or failed query
        raise
    named = [m for m in body.plan.measures if m.indicator]
    if len(body.plan.measures) == 1 and named:
        target = pick_target(ctx.catalog.indicator(named[0].indicator, named[0].version), ctx.today)
        result["target"] = {"target": target.target, "critical": target.critical} if target else None
    return result


@router.post("/queries/rows")
def rows(body: QueryIn, actor: Actor = Depends(viewer)):
    return run_rows(actor.query("underlying rows"), body.plan)


@router.get("/filter-values")
def filter_values(term: str, q: str = "", actor: Actor = Depends(viewer)):
    return {"items": filter_choices(actor.query("filter values"), term, q)}


@router.get("/catalog")
def catalog(actor: Actor = Depends(viewer)):
    """Approved measures and breakdowns with the datasets they work on. The editor offers only these."""
    from ..engine import formula

    found = actor.query().catalog

    def datasets(slugs: list[str]) -> list[str]:
        sets = [{ds.id for _, ds in found.mapped_fields(s)} if s in found.terms else set() for s in slugs]
        return sorted(set.intersection(*sets)) if sets else []

    reach = {}
    for slug, term in found.terms.items():
        if term.kind == "dimension":
            reach[slug] = [ds.id for ds in found.datasets.values() if found.field_for(slug, ds)]
    return {
        "indicators": [
            {"slug": i.slug, "name": i.name, "kind": i.kind, "unit": i.unit, "grain": i.grain, "breakdowns": i.breakdowns,
             "datasets": datasets(formula.terms(formula.parse(i.formula)))}
            for i in sorted(found.indicators.values(), key=lambda i: i.name)
        ],
        "measures": [
            {"slug": t.slug, "name": t.name, "unit": t.unit, "datasets": datasets([t.slug])}
            for t in sorted(found.terms.values(), key=lambda t: t.name) if t.kind == "measure"
        ],
        "dimensions": [
            {"slug": t.slug, "name": t.name, "parent": t.parent_slug, "datasets": reach[t.slug]}
            for t in sorted(found.terms.values(), key=lambda t: t.name) if t.kind == "dimension"
        ],
        "datasets": [{"id": ds.id, "label": ds.label, "has_time": bool(ds.time_field_path)} for ds in found.datasets.values()],
    }  # fmt: skip


# --- Dashboards -------------------------------------------------------------


class BoardIn(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    description: str = ""
    domain: str = ""
    filters: dict = Field(default_factory=dict)
    tiles: list[c.TileIn] = Field(default_factory=list)
    refresh_every_hours: int | None = Field(default=None, ge=1, le=168)


class ShareIn(BaseModel):
    shares: list[dict]


class GenerateIn(BaseModel):
    indicators: list[str] = Field(min_length=1, max_length=12)
    name: str = ""
    kind: Literal["dashboard", "report"] = "dashboard"


class ViewIn(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    state: dict


class InsightIn(BaseModel):
    tiles: list[QueryIn] = Field(min_length=1, max_length=20)


class Feedback(BaseModel):
    useful: bool
    text: str = Field(default="", max_length=2000)


def _board_summary(actor: Actor, board: Dashboard, people: dict, favourites: set) -> dict:
    return {
        "id": board.id, "name": board.name, "description": board.description, "domain": board.domain,
        "owner": people.get(board.owner_id, ""), "own": board.owner_id == actor.user.id, "published_version": board.published_version,
        "favourite": board.id in favourites, "updated_at": board.updated_at, "last_refresh_at": board.last_refresh_at, "origin": board.origin,
    }  # fmt: skip


@router.get("/dashboards")
def dashboards(q: str = "", domain: str = "", favourite: bool = False, cursor: str | None = None, limit: int = 50, actor: Actor = Depends(viewer)):
    favourites = set(actor.db.scalars(select(Favourite.dashboard_id).where(Favourite.user_id == actor.user.id)))
    people = {u.id: u.display_name for u in actor.db.scalars(select(UserAccount))}
    boards = list(actor.db.scalars(c.visible(actor.db, actor.user).order_by(Dashboard.updated_at.desc())))
    domains = sorted({b.domain for b in boards if b.domain})
    text = q.strip().lower()
    found = [
        _board_summary(actor, b, people, favourites) for b in boards
        if (not text or text in f"{b.name} {b.description}".lower()) and (not domain or b.domain == domain) and (not favourite or b.id in favourites)
    ]  # fmt: skip
    return {**page_list(found, cursor, min(max(limit, 1), 200)), "domains": domains}


def _check_filters(filters: dict, catalog) -> dict:
    terms = list(dict.fromkeys(filters.get("terms") or []))
    if len(terms) > 10:
        raise Invalid("Use up to 10 filters on a dashboard")
    for slug in terms:
        if catalog.term(slug).kind != "dimension":
            raise Invalid("Filters use breakdowns, not measures")
    period = filters.get("period")
    return {
        "terms": terms, "defaults": {k: v for k, v in (filters.get("defaults") or {}).items() if k in terms and isinstance(v, list)},
        "period": Period.model_validate(period).model_dump(mode="json", exclude_none=True) if period else None,
    }  # fmt: skip


@router.post("/dashboards", status_code=201)
def create_dashboard(body: BoardIn, request: Request, actor: Actor = Depends(author)):
    def make():
        catalog = actor.query().catalog
        c.check_tiles(body.tiles, catalog)
        board = c.create_board(
            actor.db, actor.user, body.name, [t.model_dump() for t in body.tiles], domain=body.domain, description=body.description,
            filters=_check_filters(body.filters, catalog) if body.filters else None,
        )  # fmt: skip
        actor.audit("dashboard.create", object_type="dashboard", object_id=board.id, object_name=board.name)
        return {"id": board.id}

    return once(request, actor, make)


@router.post("/dashboards/generate", status_code=201)
def generate(body: GenerateIn, request: Request, actor: Actor = Depends(require("indicators.define"))):
    """A card, a trend and a breakdown for each selected KPI or KRI, as an editable draft."""

    def make():
        ctx = actor.query()
        rules = c.standing_rules(actor.db, actor.user)
        slugs = list(dict.fromkeys(body.indicators))
        tiles = tiles_for_indicators(slugs, ctx.catalog, rules["trend_chart"])
        name = body.name or " and ".join(ctx.catalog.label(s) for s in slugs[:3])
        if body.kind == "report":
            row = ReportRequest(
                user_id=actor.user.id, title=name, form={"measures": slugs[:5], "breakdowns": ["month"]}, status="ready", saved=True,
                content={"tiles": pin_versions_in_place(tiles, ctx), "summary": {"sentences": [], "facts": [], "engine": ""}}, finished_at=utcnow(),
            )  # fmt: skip
            actor.db.add(row)
            actor.db.flush()
            actor.audit("report.generate", object_type="report", object_id=row.id, object_name=name)
            return {"id": row.id, "kind": "report"}
        if "dashboards.create" not in actor.permissions:
            raise Forbidden("Your role can generate reports but not dashboards")
        domain = ctx.catalog.indicators[slugs[0]].domain
        board = c.create_board(actor.db, actor.user, name, tiles, origin="indicators", domain=domain, filters=c.suggested_filters(tiles, ctx.catalog))
        actor.audit("dashboard.generate", object_type="dashboard", object_id=board.id, object_name=name, detail={"indicators": slugs})
        return {"id": board.id, "kind": "dashboard"}

    return once(request, actor, make)


def pin_versions_in_place(tiles: list[dict], ctx) -> list[dict]:
    pinned = pin_versions(tiles, ctx)
    return [{**item, "plan": saved["plan"]} for item, saved in zip(tiles, pinned, strict=True)]


@router.get("/dashboards/{item_id}")
def dashboard(item_id: str, draft: bool = False, version: int | None = None, actor: Actor = Depends(viewer)):
    board = c.get_board(actor.db, actor.user, item_id)
    editable = c.can_edit(actor.user, board) and "dashboards.create" in actor.permissions
    show_draft = editable and (draft or not board.published_version)
    content = c.snapshot(board) if show_draft else c.published_content(actor.db, board, version if editable else None)
    if not content:
        raise NotFound()
    people = {u.id: u.display_name for u in actor.db.scalars(select(UserAccount))}
    favourites = set(actor.db.scalars(select(Favourite.dashboard_id).where(Favourite.user_id == actor.user.id)))
    views = actor.db.scalars(select(SavedView).where(SavedView.user_id == actor.user.id, SavedView.dashboard_id == board.id).order_by(SavedView.name))
    published = c.published_content(actor.db, board)
    return {
        **_board_summary(actor, board, people, favourites), **content, "id": board.id, "is_draft": show_draft, "can_edit": editable,
        "row_version": board.row_version, "refresh_every_hours": board.refresh_every_hours,
        "unpublished_changes": editable and published is not None and published != c.snapshot(board),
        "views": [{"id": v.id, "name": v.name, "state": v.state} for v in views],
    }  # fmt: skip


@router.put("/dashboards/{item_id}")
def update_dashboard(item_id: str, body: BoardIn, request: Request, actor: Actor = Depends(author)):
    board = c.get_board(actor.db, actor.user, item_id, edit=True)
    check_version(request, board)
    catalog = actor.query().catalog
    c.check_tiles(body.tiles, catalog)
    board.name, board.description, board.domain = body.name, body.description, body.domain
    board.filters, board.refresh_every_hours = _check_filters(body.filters, catalog), body.refresh_every_hours
    c.set_tiles(actor.db, board, body.tiles)
    board.updated_at = utcnow()
    actor.audit("dashboard.update", object_type="dashboard", object_id=board.id, object_name=board.name)
    actor.db.flush()
    return {"id": board.id, "row_version": board.row_version}


@router.delete("/dashboards/{item_id}", status_code=204)
def delete_dashboard(item_id: str, actor: Actor = Depends(author)):
    board = c.get_board(actor.db, actor.user, item_id, edit=True)
    actor.audit("dashboard.delete", object_type="dashboard", object_id=board.id, object_name=board.name)
    actor.db.delete(board)


@router.post("/dashboards/{item_id}/publish")
def publish(item_id: str, actor: Actor = Depends(author)):
    board = c.get_board(actor.db, actor.user, item_id, edit=True)
    version = c.publish(actor.db, board)
    actor.audit("dashboard.publish", object_type="dashboard", object_id=board.id, object_name=board.name, detail={"version": version})
    return {"version": version}


@router.get("/dashboards/{item_id}/versions")
def board_versions(item_id: str, actor: Actor = Depends(author)):
    board = c.get_board(actor.db, actor.user, item_id, edit=True)
    people = {u.id: u.display_name for u in actor.db.scalars(select(UserAccount))}
    rows = actor.db.scalars(select(DashboardVersion).where(DashboardVersion.dashboard_id == board.id).order_by(DashboardVersion.version.desc()))
    return {"items": [{"version": v.version, "created_at": v.created_at, "by": people.get(v.created_by, ""), "tiles": len(v.content["tiles"]), "current": v.version == board.published_version} for v in rows]}


@router.post("/dashboards/{item_id}/rollback/{version}")
def rollback(item_id: str, version: int, actor: Actor = Depends(author)):
    """Shows an earlier published version again and copies it into the draft."""
    board = c.get_board(actor.db, actor.user, item_id, edit=True)
    content = c.published_content(actor.db, board, version)
    if not content:
        raise NotFound()
    old = board.published_version
    board.name, board.description, board.domain, board.filters = (content[k] for k in ("name", "description", "domain", "filters"))
    c.set_tiles(actor.db, board, [c.TileIn.model_validate(t) for t in content["tiles"]])
    board.published_version = version
    actor.audit("dashboard.rollback", object_type="dashboard", object_id=board.id, object_name=board.name, detail={"old": old, "new": version})
    return {"version": version}


@router.get("/dashboards/{item_id}/shares")
def shares(item_id: str, actor: Actor = Depends(author)):
    board = c.get_board(actor.db, actor.user, item_id, edit=True)
    names = {u.id: u.display_name for u in actor.db.scalars(select(UserAccount))} | {g.id: g.name for g in actor.db.scalars(select(UserGroup))}
    rows = actor.db.scalars(select(DashboardShare).where(DashboardShare.dashboard_id == board.id))
    groups = [{"id": g.id, "name": g.name} for g in actor.db.scalars(select(UserGroup).order_by(UserGroup.name))]
    return {"items": [{"subject_type": s.subject_type, "subject_id": s.subject_id, "name": names.get(s.subject_id, "Everyone")} for s in rows], "groups": groups}


@router.put("/dashboards/{item_id}/shares")
def set_shares(item_id: str, body: ShareIn, actor: Actor = Depends(author)):
    """Sharing shows the page. Row and column rules still decide which data each person sees."""
    board = c.get_board(actor.db, actor.user, item_id, edit=True)
    wanted = set()
    for item in body.shares:
        kind, subject = item.get("subject_type"), str(item.get("subject_id") or "")
        if kind == "everyone":
            subject = ""
        elif kind in ("user", "group"):
            find(actor.db, UserAccount if kind == "user" else UserGroup, subject)
        else:
            raise Invalid("Share with a user, a group or everyone")
        wanted.add((kind, subject))
    before = {(s.subject_type, s.subject_id) for s in actor.db.scalars(select(DashboardShare).where(DashboardShare.dashboard_id == board.id))}
    actor.db.execute(delete(DashboardShare).where(DashboardShare.dashboard_id == board.id))
    actor.db.add_all(DashboardShare(dashboard_id=board.id, subject_type=k, subject_id=s) for k, s in wanted)
    actor.audit("dashboard.share", object_type="dashboard", object_id=board.id, object_name=board.name, detail={"old": sorted(before), "new": sorted(wanted)})
    return {"count": len(wanted)}


@router.put("/dashboards/{item_id}/favourite")
def favourite(item_id: str, on: bool = True, actor: Actor = Depends(viewer)):
    board = c.get_board(actor.db, actor.user, item_id)
    row = actor.db.get(Favourite, (actor.user.id, board.id))
    if on and not row:
        actor.db.add(Favourite(user_id=actor.user.id, dashboard_id=board.id))
    elif not on and row:
        actor.db.delete(row)
    return {"favourite": on}


@router.post("/dashboards/{item_id}/views", status_code=201)
def save_view(item_id: str, body: ViewIn, actor: Actor = Depends(viewer)):
    board = c.get_board(actor.db, actor.user, item_id)
    if len(str(body.state)) > 20_000:
        raise Invalid("This view is too large to save")
    row = actor.db.scalar(select(SavedView).where(SavedView.user_id == actor.user.id, SavedView.dashboard_id == board.id, SavedView.name == body.name))
    if row:
        row.state = body.state
    else:
        row = SavedView(user_id=actor.user.id, dashboard_id=board.id, name=body.name, state=body.state)
        actor.db.add(row)
    actor.db.flush()
    return {"id": row.id, "name": row.name}


@router.delete("/views/{item_id}", status_code=204)
def delete_view(item_id: str, actor: Actor = Depends(viewer)):
    row = find(actor.db, SavedView, item_id)
    if row.user_id != actor.user.id:
        raise NotFound()
    actor.db.delete(row)


@router.post("/insights", dependencies=[Depends(ai_limit)])
def write_insights(body: InsightIn, actor: Actor = Depends(viewer)):
    """Summarises the tiles on screen with the same filters. Results come from the cache where possible."""
    ctx, results = actor.query("insights"), []
    for item in body.tiles:
        try:
            results.append(run_card(ctx, item.plan) if item.chart == "card" else run_plan(ctx, item.plan))
        except AppError:
            continue
    return insights.write(ctx, results, c.standing_rules(actor.db, actor.user)["currency"])


@router.post("/insights/feedback")
def insight_feedback(body: Feedback, actor: Actor = Depends(viewer)):
    actor.audit("insight.feedback", object_type="insight", detail=body.model_dump())
    return {"ok": True}


# --- Recommendations --------------------------------------------------------


class RecommendIn(BaseModel):
    dataset_id: str


class Dismiss(BaseModel):
    reason: str = Field(default="", max_length=500)


def _offer(row: Recommendation) -> dict:
    names = ("id", "title", "question", "reason", "content", "score", "engine", "status", "dataset_id", "created_at")
    return {n: getattr(row, n) for n in names}


@router.get("/recommendations")
def recommendations(actor: Actor = Depends(require("recommendations.use"))):
    rows = actor.db.scalars(select(Recommendation).where(Recommendation.user_id == actor.user.id, Recommendation.status == "offered").order_by(Recommendation.score.desc()))
    return {"items": [_offer(r) for r in rows]}


@router.post("/recommendations", dependencies=[Depends(ai_limit)])
def make_recommendations(body: RecommendIn, actor: Actor = Depends(require("recommendations.use"))):
    dataset = find(actor.db, Dataset, body.dataset_id)
    if not dataset.selected:
        raise NotFound()
    offers = recommend(actor.query("recommendations"), dataset)
    actor.audit("recommendation.create", object_type="dataset", object_id=dataset.id, object_name=dataset.label, detail={"count": len(offers)})
    note = "" if offers else "This dataset has no approved measures yet. Ask a Data Steward to approve terms for its fields."
    return {"items": [_offer(r) for r in offers], "note": note}


def _own_offer(actor: Actor, item_id: str) -> Recommendation:
    row = find(actor.db, Recommendation, item_id)
    if row.user_id != actor.user.id:
        raise NotFound()
    if row.status != "offered":
        raise Conflict("This recommendation was already decided")
    return row


@router.post("/recommendations/{item_id}/accept", status_code=201)
def accept(item_id: str, actor: Actor = Depends(require("recommendations.use"))):
    row = _own_offer(actor, item_id)
    ctx = actor.query()
    if row.content.get("kind") == "report" or "dashboards.create" not in actor.permissions:
        measures = {m.get("indicator") or m.get("term") for t in row.content["tiles"] for m in t["plan"]["measures"]}
        saved = ReportRequest(
            user_id=actor.user.id, title=row.title, form={"measures": sorted(measures)[:5], "breakdowns": []}, status="ready", saved=True,
            content={"tiles": pin_versions_in_place(row.content["tiles"], ctx), "summary": {"sentences": [], "facts": [], "engine": ""}}, finished_at=utcnow(),
        )  # fmt: skip
        actor.db.add(saved)
        actor.db.flush()
        result = {"kind": "report", "id": saved.id}
    else:
        tiles = row.content["tiles"]
        board = c.create_board(actor.db, actor.user, row.title, tiles, origin="recommendation", description=row.question, filters=c.suggested_filters(tiles, ctx.catalog))
        row.dashboard_id = board.id
        result = {"kind": "dashboard", "id": board.id}
    row.status = "accepted"
    actor.audit("recommendation.accept", object_type="recommendation", object_id=row.id, object_name=row.title)
    return result


@router.post("/recommendations/{item_id}/dismiss")
def dismiss(item_id: str, body: Dismiss, actor: Actor = Depends(require("recommendations.use"))):
    row = _own_offer(actor, item_id)
    row.status, row.dismiss_reason = "dismissed", body.reason
    actor.audit("recommendation.dismiss", object_type="recommendation", object_id=row.id, object_name=row.title, detail={"reason": body.reason})
    return {"ok": True}


# --- Instructions -----------------------------------------------------------


class InstructionIn(BaseModel):
    text: str = Field(min_length=3, max_length=2000)
    choices: dict[str, str] = Field(default_factory=dict)


class RuleIn(BaseModel):
    rule: str
    value: str
    scope: Literal["organisation", "personal"] = "personal"


instructor = require("instructions.use")


def _instruction(row: Instruction, people: dict | None = None) -> dict:
    names = ("id", "text", "status", "changes", "questions", "message", "engine", "created_at")
    return {**{n: getattr(row, n) for n in names}, "by": (people or {}).get(row.user_id, ""), "can_undo": row.status == "applied"}


@router.post("/instructions", status_code=201, dependencies=[Depends(ai_limit)])
def propose(body: InstructionIn, actor: Actor = Depends(instructor)):
    """Returns a preview. The only thing saved is the proposal itself."""
    ctx = actor.query("instructions")
    reading, engine = interpret(ctx, body.text, body.choices)
    changes = Changes(actor.db, actor.user, actor.permissions, ctx.catalog)
    described = [changes.describe(change) for change in reading.changes]
    row = Instruction(user_id=actor.user.id, text=body.text, changes=described, questions=reading.questions, message=" ".join(reading.problems), engine=engine)
    actor.db.add(row)
    actor.db.flush()
    actor.audit("instruction.propose", object_type="instruction", object_id=row.id, object_name=body.text, detail={"changes": len(described)})
    preview = next((d["indicator"] for d in described if d["op"] == "set_target" and d["check"] != BLOCKED), None)
    preview = preview or next((d["indicator"] for d in described if d["op"] == "add_tile"), None)
    limits = next(({k: d.get(k) for k in ("target", "critical")} for d in described if d["op"] == "set_target"), None)
    return {**_instruction(row), "preview_indicator": preview, "preview_limits": limits}


def _own_instruction(actor: Actor, item_id: str) -> Instruction:
    row = find(actor.db, Instruction, item_id)
    if row.user_id != actor.user.id:
        raise NotFound()
    return row


@router.post("/instructions/{item_id}/confirm")
def confirm(item_id: str, request: Request, actor: Actor = Depends(instructor)):
    def make():
        row = _own_instruction(actor, item_id)
        if row.status != "proposed":
            raise Conflict("This instruction was already handled")
        allowed = [change for change in row.changes if change["check"] != BLOCKED]
        if not allowed or row.questions:
            raise Invalid("Answer the open questions first" if row.questions else "None of the changes can be applied")
        changes = Changes(actor.db, actor.user, actor.permissions, actor.query().catalog)
        row.undo_log = [changes.apply(change) for change in allowed]
        row.status = "applied"
        lines = [f"{r['item']}: {r['new']}" for change in allowed for r in change["rows"]]
        actor.audit("instruction.confirm", object_type="instruction", object_id=row.id, object_name=row.text, detail={"changes": lines})
        waiting = sum(change["check"] == "needs_approval" for change in allowed)
        return {"status": "applied", "applied": len(allowed), "waiting_for_approval": waiting}

    return once(request, actor, make, 200)


@router.post("/instructions/{item_id}/cancel")
def cancel_instruction(item_id: str, actor: Actor = Depends(instructor)):
    row = _own_instruction(actor, item_id)
    if row.status == "proposed":
        row.status = "cancelled"
    return {"status": row.status}


@router.post("/instructions/{item_id}/undo")
def undo(item_id: str, actor: Actor = Depends(instructor)):
    """All or nothing: a conflict with a later edit leaves everything as it is and says why."""
    row = _own_instruction(actor, item_id)
    if row.status != "applied":
        raise Conflict("There is nothing to undo")
    changes = Changes(actor.db, actor.user, actor.permissions, actor.query().catalog)
    notes = [changes.undo(entry) for entry in reversed(row.undo_log)]
    row.status = "undone"
    actor.audit("instruction.undo", object_type="instruction", object_id=row.id, object_name=row.text, detail={"notes": notes})
    return {"status": "undone", "notes": notes}


@router.get("/instructions")
def instruction_history(actor: Actor = Depends(instructor)):
    people = {u.id: u.display_name for u in actor.db.scalars(select(UserAccount))}
    shown = select(Instruction).where(Instruction.status.in_(("applied", "undone")), Instruction.user_id == actor.user.id)
    return {"items": [_instruction(r, people) for r in actor.db.scalars(shown.order_by(Instruction.created_at.desc()).limit(50))]}


@router.get("/standing-instructions")
def rules(actor: Actor = Depends(instructor)):
    rows = actor.db.scalars(select(StandingInstruction).where(StandingInstruction.user_id.in_(("", actor.user.id))))
    items = [{"id": r.id, "scope": r.scope, "rule": r.rule, "label": c.RULES[r.rule], "value": r.value} for r in rows]
    return {"items": items, "in_force": c.standing_rules(actor.db, actor.user), "rules": c.RULES}


@router.put("/standing-instructions")
def save_rule(body: RuleIn, actor: Actor = Depends(instructor)):
    if (body.scope == "organisation" or body.rule == "fiscal_year_start_month") and "platform.manage" not in actor.permissions:
        raise Forbidden("Only a Platform Admin can set rules for everyone")
    old = c.set_rule(actor.db, actor.user, body.scope, body.rule, body.value)
    actor.audit("rule.set", object_type="rule", object_name=body.rule, detail={"scope": body.scope, "old": old, "new": body.value})
    return {"ok": True}


@router.delete("/standing-instructions/{item_id}", status_code=204)
def delete_rule(item_id: str, actor: Actor = Depends(instructor)):
    row = find(actor.db, StandingInstruction, item_id)
    if row.user_id != actor.user.id and "platform.manage" not in actor.permissions:
        raise Forbidden("Only a Platform Admin can change rules for everyone")
    actor.audit("rule.delete", object_type="rule", object_name=row.rule, detail={"scope": row.scope, "old": row.value})
    actor.db.delete(row)


# --- Ad hoc reports ---------------------------------------------------------


class ReadIn(BaseModel):
    text: str = Field(min_length=2, max_length=1000)


class ReportIn(BaseModel):
    form: ReportForm
    text: str = Field(default="", max_length=1000)
    title: str = Field(default="", max_length=300)


class ReportPatch(BaseModel):
    title: str | None = Field(default=None, min_length=1, max_length=300)
    saved: bool | None = None


requester = require("reports.request")


def _report(row: ReportRequest, full: bool = False) -> dict:
    names = ("id", "title", "text", "form", "status", "message", "saved", "created_at", "finished_at")
    return {**{n: getattr(row, n) for n in names}, **({"content": row.content} if full else {})}


def _own_report(actor: Actor, item_id: str) -> ReportRequest:
    row = find(actor.db, ReportRequest, item_id)
    if row.user_id != actor.user.id:
        raise NotFound()
    return row


@router.post("/aura", dependencies=[Depends(ai_limit)])
def ask_aura(body: ReadIn, actor: Actor = Depends(requester)):
    """Answers a question from a governed query. The reply uses only figures that query returned."""
    return aura_answer(actor.query("adhoc"), body.text)


@router.post("/reports/read", dependencies=[Depends(ai_limit)])
def read_text(body: ReadIn, actor: Actor = Depends(requester)):
    """Fills in the form from free text so the person can check it before running."""
    return read_request(actor.query("adhoc"), body.text)


@router.post("/reports", status_code=202)
def request_report(body: ReportIn, request: Request, actor: Actor = Depends(requester)):
    def make():
        limit_rate(f"ai:{actor.real_user.id}", 30)
        ctx = actor.query()
        for slug in body.form.measures:
            if slug not in ctx.catalog.indicators:
                ctx.catalog.term(slug)
        row = ReportRequest(user_id=actor.user.id, title=body.title or title_for(body.form, ctx), text=body.text, form=body.form.model_dump(mode="json", exclude_none=True))
        actor.db.add(row)
        actor.db.flush()
        enqueue(actor.db, "report", {"report_id": row.id})
        return _report(row)

    return once(request, actor, make, 202)


@router.get("/reports")
def reports(actor: Actor = Depends(requester)):
    rows = actor.db.scalars(select(ReportRequest).where(ReportRequest.user_id == actor.user.id).order_by(ReportRequest.created_at.desc()).limit(100))
    return {"items": [_report(r) for r in rows]}


@router.get("/reports/{item_id}")
def report(item_id: str, actor: Actor = Depends(requester)):
    return _report(_own_report(actor, item_id), full=True)


@router.patch("/reports/{item_id}")
def change_report(item_id: str, body: ReportPatch, actor: Actor = Depends(requester)):
    row = _own_report(actor, item_id)
    if body.saved and row.status != "ready":
        raise Conflict("Only a finished report can be saved")
    for name, value in body.model_dump(exclude_none=True).items():
        setattr(row, name, value)
    return _report(row)


@router.post("/reports/{item_id}/cancel")
def cancel_report(item_id: str, actor: Actor = Depends(requester)):
    row = _own_report(actor, item_id)
    if row.status not in ("queued", "running"):
        raise Conflict("This report has already finished")
    row.status, row.finished_at = "cancelled", utcnow()
    return _report(row)


class ToBoard(BaseModel):
    dashboard_id: str | None = None


@router.post("/reports/{item_id}/dashboard", status_code=201)
def report_to_dashboard(item_id: str, body: ToBoard, actor: Actor = Depends(author)):
    row = _own_report(actor, item_id)
    if row.status != "ready":
        raise Conflict("Only a finished report can be added to a dashboard")
    tiles = [{k: t[k] for k in ("title", "chart", "plan", "options", "x", "y", "w", "h")} for t in row.content["tiles"]]
    if body.dashboard_id:
        board = c.get_board(actor.db, actor.user, body.dashboard_id, edit=True)
        bottom = max((t.y + t.h for t in board.tiles), default=0)
        from ..models import Tile

        board.tiles.extend(Tile(**{**t, "y": t["y"] + bottom}) for t in tiles)
    else:
        board = c.create_board(actor.db, actor.user, row.title, tiles, origin="report", filters=c.suggested_filters(tiles, actor.query().catalog))
    actor.audit("report.to_dashboard", object_type="dashboard", object_id=board.id, object_name=board.name)
    return {"id": board.id}


# --- Schedules --------------------------------------------------------------


class ScheduleIn(BaseModel):
    name: str = Field(min_length=1, max_length=300)
    object_type: Literal["report", "dashboard"]
    object_id: str
    frequency: Literal["daily", "weekly", "monthly"]
    at_time: str = Field(default="07:00", pattern=r"^([01]\d|2[0-3]):[0-5]\d$")
    weekday: int = Field(default=0, ge=0, le=6)
    day_of_month: int = Field(default=1, ge=1, le=31)
    timezone: str = ""
    format: Literal["pdf", "pptx", "xlsx"] = "pdf"
    recipient_ids: list[str] = Field(min_length=1, max_length=200)
    enabled: bool = True


scheduler = require("schedules.create")


def _schedule(row: Schedule, people: dict) -> dict:
    names = ("id", "name", "object_type", "object_id", "frequency", "at_time", "weekday", "day_of_month", "timezone", "format", "recipient_ids", "enabled", "next_run_at", "last_run_at", "last_result")
    return {**{n: getattr(row, n) for n in names}, "recipients": [people.get(r, "") for r in row.recipient_ids]}


@router.get("/schedules")
def schedules(actor: Actor = Depends(scheduler)):
    people = {u.id: u.display_name for u in actor.db.scalars(select(UserAccount))}
    return {"items": [_schedule(s, people) for s in actor.db.scalars(select(Schedule).where(Schedule.owner_id == actor.user.id).order_by(Schedule.name))]}


@router.post("/schedules", status_code=201)
def create_schedule(body: ScheduleIn, actor: Actor = Depends(scheduler)):
    if body.object_type == "report":
        source = _own_report(actor, body.object_id)
        if source.status != "ready":
            raise Conflict("Only a finished report can be scheduled")
        source.saved = True
    else:
        source = c.get_board(actor.db, actor.user, body.object_id)
        if not source.published_version:
            raise Conflict("Publish the dashboard before scheduling it")
    known = set(actor.db.scalars(select(UserAccount.id).where(UserAccount.id.in_(body.recipient_ids), UserAccount.disabled.is_(False))))
    if set(body.recipient_ids) - known:
        raise Invalid("A recipient does not exist or is disabled", field="recipient_ids")
    values = body.model_dump()
    values["timezone"] = values["timezone"] or get_setting(actor.db, "timezone")
    if values["timezone"] not in available_timezones():
        raise Invalid("Choose a time zone from the list", field="timezone")
    row = Schedule(owner_id=actor.user.id, **values)
    row.next_run_at = next_run(row)
    actor.db.add(row)
    actor.db.flush()
    actor.audit("schedule.create", object_type="schedule", object_id=row.id, object_name=row.name, detail={"frequency": row.frequency, "recipients": len(row.recipient_ids)})
    return _schedule(row, {})


def _own_schedule(actor: Actor, item_id: str) -> Schedule:
    row = find(actor.db, Schedule, item_id)
    if row.owner_id != actor.user.id:
        raise NotFound()
    return row


@router.post("/schedules/{item_id}/run", status_code=202)
def run_schedule(item_id: str, actor: Actor = Depends(scheduler)):
    row = _own_schedule(actor, item_id)
    return {"job_id": enqueue(actor.db, "deliver", {"schedule_id": row.id}).id}


@router.delete("/schedules/{item_id}", status_code=204)
def delete_schedule(item_id: str, actor: Actor = Depends(scheduler)):
    row = _own_schedule(actor, item_id)
    actor.audit("schedule.delete", object_type="schedule", object_id=row.id, object_name=row.name)
    actor.db.delete(row)


# --- Exports ----------------------------------------------------------------


class ExportIn(BaseModel):
    title: str = Field(min_length=1, max_length=300)
    format: str
    paper: Literal["Letter", "A4"] = "Letter"
    tiles: list[dict] = Field(min_length=1, max_length=40)
    filters: list[str] = Field(default_factory=list, max_length=40)
    summary: list[str] = Field(default_factory=list, max_length=10)
    summary_engine: str = ""


@router.post("/exports", status_code=202)
def create_export(body: ExportIn, request: Request, actor: Actor = Depends(require("exports.create"))):
    """Stores the plans on screen and makes the file in the background with the same access rules."""

    def make():
        if body.format not in FORMATS:
            raise Invalid("Choose PDF, PowerPoint, Excel or CSV")
        ensure_can_export(all_settings(actor.db), actor.roles)
        if body.format == "csv" and len([t for t in body.tiles if t.get("plan")]) != 1:
            raise Invalid("CSV holds one table. Export a single tile, or choose Excel for the whole page.")
        snapshot = {
            "tiles": pin_versions(body.tiles, actor.query()), "filters": [str(f)[:300] for f in body.filters], "paper": body.paper,
            "currency": c.standing_rules(actor.db, actor.user)["currency"], "summary": [str(s)[:1000] for s in body.summary], "summary_engine": body.summary_engine,
        }  # fmt: skip
        job = ExportJob(user_id=actor.user.id, title=body.title, format=body.format, snapshot=snapshot)
        actor.db.add(job)
        actor.db.flush()
        enqueue(actor.db, "export", {"export_id": job.id})
        return _export(job)

    return once(request, actor, make, 202)


def _export(row: ExportJob) -> dict:
    names = ("id", "title", "format", "status", "message", "file_name", "size_bytes", "truncated", "created_at", "expires_at")
    return {n: getattr(row, n) for n in names}


@router.get("/exports")
def exports(actor: Actor = Depends(current)):
    rows = actor.db.scalars(select(ExportJob).where(ExportJob.user_id == actor.user.id).order_by(ExportJob.created_at.desc()).limit(100))
    return {"items": [_export(r) for r in rows]}


MEDIA = {
    "pdf": "application/pdf", "csv": "text/csv; charset=utf-8",
    "pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
    "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
}  # fmt: skip


@router.get("/exports/{item_id}/file")
def export_file(item_id: str, actor: Actor = Depends(current)):
    """Only the person who asked can download, and only until the file expires."""
    row = find(actor.db, ExportJob, item_id)
    if row.user_id != actor.user.id or actor.previewing:
        raise NotFound()
    if row.status != "ready" or not row.expires_at or row.expires_at < utcnow():
        raise NotFound("This file is not ready or has expired")
    ensure_can_export(all_settings(actor.db), actor.roles)
    actor.audit("export.download", object_type="export", object_id=row.id, object_name=row.file_name)
    headers = {"Content-Disposition": f'attachment; filename="{row.file_name}"', "Content-Length": str(row.size_bytes)}
    return StreamingResponse(storage().stream(row.storage_key), media_type=MEDIA[row.format], headers=headers)


# --- Home -------------------------------------------------------------------


@router.get("/home")
def home(actor: Actor = Depends(viewer)):
    favourites = set(actor.db.scalars(select(Favourite.dashboard_id).where(Favourite.user_id == actor.user.id)))
    people = {u.id: u.display_name for u in actor.db.scalars(select(UserAccount))}
    boards = list(actor.db.scalars(c.visible(actor.db, actor.user).order_by(Dashboard.updated_at.desc()).limit(50)))
    boards.sort(key=lambda b: b.id not in favourites)
    reports_ = actor.db.scalars(select(ReportRequest).where(ReportRequest.user_id == actor.user.id).order_by(ReportRequest.created_at.desc()).limit(5))
    offered = 0
    if "recommendations.use" in actor.permissions:
        offered = actor.db.scalar(select(func.count()).select_from(Recommendation).where(Recommendation.user_id == actor.user.id, Recommendation.status == "offered"))
    return {
        "dashboards": [_board_summary(actor, b, people, favourites) for b in boards[:6]],
        "reports": [_report(r) for r in reports_], "recommendations": offered, "today": date.today().isoformat(), "now": datetime.now().isoformat(),
    }  # fmt: skip
