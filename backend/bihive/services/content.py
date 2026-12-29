"""Dashboards: who can see them, publishing, versions, filters and tiles."""

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from ..db import utcnow
from ..engine.plan import QueryPlan
from ..engine.resolve import Catalog
from ..errors import Forbidden, Invalid, NotFound
from ..models import (
    Dashboard,
    DashboardShare,
    DashboardVersion,
    GroupMember,
    StandingInstruction,
    Tile,
    UserAccount,
)
from .generate import CHARTS, DEFAULT_PERIOD
from .settings import get_setting


class TileIn(BaseModel):
    model_config = ConfigDict(extra="ignore")
    id: str | None = None
    title: str = Field(min_length=1, max_length=300)
    chart: str
    plan: dict | None = None
    options: dict = Field(default_factory=dict)
    x: int = Field(ge=0, le=11)
    y: int = Field(ge=0, le=500)
    w: int = Field(ge=2, le=12)
    h: int = Field(ge=1, le=12)


def can_edit(user: UserAccount, board: Dashboard) -> bool:
    return board.owner_id == user.id


def _shared_ids(db: Session, user: UserAccount):
    groups = select(GroupMember.group_id).where(GroupMember.user_id == user.id)
    return select(DashboardShare.dashboard_id).where(
        or_(
            DashboardShare.subject_type == "everyone",
            (DashboardShare.subject_type == "user") & (DashboardShare.subject_id == user.id),
            (DashboardShare.subject_type == "group") & DashboardShare.subject_id.in_(groups),
        )
    )


def visible(db: Session, user: UserAccount):
    """Own dashboards, and published ones shared with the person or their groups."""
    shared = Dashboard.published_version.is_not(None) & Dashboard.id.in_(_shared_ids(db, user))
    return select(Dashboard).where(or_(Dashboard.owner_id == user.id, shared))


def can_view(db: Session, user: UserAccount, board: Dashboard) -> bool:
    if can_edit(user, board):
        return True
    return db.scalar(visible(db, user).where(Dashboard.id == board.id)) is not None


def get_board(db: Session, user: UserAccount, board_id: str, *, edit: bool = False) -> Dashboard:
    board = db.get(Dashboard, board_id)
    if not board or not can_view(db, user, board):
        raise NotFound()
    if edit and not can_edit(user, board):
        raise Forbidden("Only the owner can change this dashboard")
    return board


def check_tiles(tiles: list[TileIn], catalog: Catalog) -> None:
    """Accepts approved measures and breakdowns only."""
    if len(tiles) > 40:
        raise Invalid("A dashboard can hold up to 40 tiles")
    for item in tiles:
        if item.chart not in CHARTS:
            raise Invalid(f"{item.chart} is not a chart type")
        if item.x + item.w > 12:
            raise Invalid(f"{item.title} is wider than the page")
        if item.chart == "text":
            item.plan = None
            continue
        plan = QueryPlan.model_validate(item.plan or {})
        for m in plan.measures:
            catalog.indicator(m.indicator, m.version) if m.indicator else catalog.term(m.term)
        for name in plan.dimensions:
            if name not in ("day", "week", "month", "quarter", "year"):
                catalog.term(name)


def set_tiles(db: Session, board: Dashboard, tiles: list[TileIn]) -> None:
    known = {t.id: t for t in board.tiles}
    kept = []
    for item in tiles:
        values = item.model_dump(exclude={"id"})
        row = known.get(item.id or "")
        if row:
            for name, value in values.items():
                setattr(row, name, value)
        else:
            row = Tile(**values)
        kept.append(row)
    board.tiles[:] = kept


def snapshot(board: Dashboard) -> dict:
    names = ("id", "title", "chart", "plan", "options", "x", "y", "w", "h")
    return {
        "name": board.name, "description": board.description, "domain": board.domain, "filters": board.filters,
        "tiles": [{n: getattr(t, n) for n in names} for t in board.tiles],
    }  # fmt: skip


def publish(db: Session, board: Dashboard) -> int:
    if not board.tiles:
        raise Invalid("Add at least one tile before publishing")
    last = db.scalar(select(func.max(DashboardVersion.version)).where(DashboardVersion.dashboard_id == board.id)) or 0
    db.add(DashboardVersion(dashboard_id=board.id, version=last + 1, content=snapshot(board)))
    board.published_version, board.last_refresh_at = last + 1, utcnow()
    return last + 1


def published_content(db: Session, board: Dashboard, version: int | None = None) -> dict | None:
    wanted = version or board.published_version
    if not wanted:
        return None
    row = db.scalar(
        select(DashboardVersion).where(DashboardVersion.dashboard_id == board.id, DashboardVersion.version == wanted)
    )
    return row.content if row else None


def create_board(db: Session, user: UserAccount, name: str, tiles: list[dict], *, origin="manual", domain="", description="", filters=None) -> Dashboard:
    board = Dashboard(
        name=name[:200], description=description, domain=domain, owner_id=user.id, origin=origin,
        filters=filters or {"terms": [], "defaults": {}, "period": DEFAULT_PERIOD},
    )  # fmt: skip
    db.add(board)
    db.flush()
    set_tiles(db, board, [TileIn.model_validate(t) for t in tiles])
    db.flush()
    return board


def suggested_filters(tiles: list[dict], catalog: Catalog) -> dict:
    """Shared dimensions that work on at least one tile, those that fit most tiles first."""
    from ..engine import formula

    counts: dict[str, int] = {}
    for item in tiles:
        if not item.get("plan"):
            continue
        for m in item["plan"]["measures"][:1]:
            slug = m.get("indicator") or m.get("term")
            slugs = formula.terms(formula.parse(catalog.indicators[slug].formula)) if slug in catalog.indicators else [slug]
            datasets = [d for _, d in catalog.mapped_fields(slugs[0])] if slugs[0] in catalog.terms else []
            for term in catalog.terms.values():
                if term.kind == "dimension" and datasets and catalog.field_for(term.slug, datasets[0]):
                    distinct = (catalog.field_for(term.slug, datasets[0])[0].profile or {}).get("distinct", 0)
                    if 2 <= distinct <= 50:
                        counts[term.slug] = counts.get(term.slug, 0) + 1
    terms = sorted(counts, key=lambda s: (-counts[s], s))[:4]
    return {"terms": terms, "defaults": {}, "period": DEFAULT_PERIOD}


# --- Standing instructions --------------------------------------------------

RULES = {
    "currency": "Currency of the source data",
    "fiscal_year_start_month": "First month of the fiscal year",
    "trend_chart": "Preferred chart for trends",
}


def standing_rules(db: Session, user: UserAccount) -> dict:
    """Rules in force for a person. Organisation rules win over personal ones."""
    rules = {"currency": get_setting(db, "currency"), "trend_chart": "line"}
    rows = db.scalars(select(StandingInstruction).where(StandingInstruction.user_id.in_(("", user.id))))
    for row in sorted(rows, key=lambda r: r.scope == "organisation"):
        rules[row.rule] = row.value
    return rules


def check_rule(rule: str, value: str) -> str:
    value = str(value).strip()
    if rule not in RULES:
        raise Invalid("This rule is not supported")
    if rule == "currency" and not (len(value) == 3 and value.isalpha()):
        raise Invalid("Use a three-letter currency code such as USD")
    if rule == "trend_chart" and value not in ("line", "area", "bar"):
        raise Invalid("Choose line, area or bar")
    if rule == "fiscal_year_start_month" and not (value.isdigit() and 1 <= int(value) <= 12):
        raise Invalid("Choose a month from 1 to 12")
    return value.upper() if rule == "currency" else value


def check_currency(db: Session, user: UserAccount, scope: str, value: str) -> None:
    """The rule names the currency of the source data. It never relabels amounts without converting them."""
    if scope != "organisation" and value != standing_rules(db, user)["currency"]:
        raise Invalid(
            "Amounts cannot be converted because no exchange rates are connected. "
            "A Platform Admin can set the currency that the source data uses."
        )


def set_rule(db: Session, user: UserAccount, scope: str, rule: str, value: str) -> str | None:
    """Saves a rule and returns the earlier value."""
    from .settings import update_settings

    value, owner = check_rule(rule, value), "" if scope == "organisation" else user.id
    if rule == "currency":
        check_currency(db, user, scope, value)
    if rule == "fiscal_year_start_month":
        old = get_setting(db, rule)
        update_settings(db, {rule: int(value)})
        return str(old)
    row = db.scalar(select(StandingInstruction).where(StandingInstruction.rule == rule, StandingInstruction.user_id == owner))
    old = row.value if row else None
    if row:
        row.value = value
    else:
        db.add(StandingInstruction(scope=scope, user_id=owner, rule=rule, value=value))
    return old
