"""Runs plans: access rules, compile, cache, execute, log. Every number in BIHive comes through here."""

import hashlib
import json
import time
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy.orm import Session

from ..config import get_settings
from ..connectors.base import Limits
from ..connectors.registry import breaker, connector_for
from ..context import correlation_id, redact
from ..db import utcnow
from ..errors import AppError, NoDataAccess, PlanError, SourceUnavailable
from ..models import QueryLog, UserAccount
from ..services.settings import get_setting
from . import formula
from .cache import cache
from .mongo import read_bucket
from .plan import (
    GRAINS,
    Measure,
    Period,
    QueryPlan,
    next_period,
    period_bounds,
    period_start,
    previous_period,
)
from .policy import EffectivePolicy, effective_policy
from .resolve import Catalog, Ref, Resolved, resolve
from .sql import GROUP_SIZE

STALE_SECONDS = 24 * 3600
ROWS_ON_SCREEN = 1000


@dataclass
class QueryContext:
    """Everything needed to run queries for one person. Built once for each request or job."""

    db: Session
    user: UserAccount
    purpose: str = "dashboard"
    catalog: Catalog = None
    policy: EffectivePolicy = None
    today: date = None
    fiscal_start: int = 1
    refresh: bool = False
    extra: dict = field(default_factory=dict)

    def __post_init__(self):
        self.catalog = self.catalog or Catalog(self.db)
        self.policy = self.policy or effective_policy(self.db, self.user)
        self.fiscal_start = get_setting(self.db, "fiscal_year_start_month")
        self.today = self.today or datetime.now(ZoneInfo(get_setting(self.db, "timezone"))).date()


def _log(ctx: QueryContext, resolved: Resolved | None, statement: str, started: float, rows: int, *, cached=False, outcome="success"):
    ctx.db.add(
        QueryLog(
            user_id=ctx.user.id,
            user_name=ctx.user.email,
            purpose=ctx.purpose,
            connection_name=resolved.connection.name if resolved else "",
            dataset_path=resolved.dataset.path if resolved else "",
            statement=redact(statement),
            duration_ms=int((time.perf_counter() - started) * 1000),
            rows=rows,
            cached=cached,
            outcome=outcome,
            correlation_id=correlation_id.get(),
        )
    )


def _columns(resolved: Resolved) -> list[dict]:
    columns = [
        {
            "key": d.key,
            "label": d.label,
            "role": "time" if d.grain else "dimension",
            "type": "date" if d.grain else d.ref.field.data_type,
            "grain": d.grain,
        }
        for d in resolved.dimensions
    ]
    for m in resolved.measures:
        additive = formula.is_additive(m.tree) and all(
            resolved.leaves[slug][1] in ("sum", "count") for slug in formula.terms(m.tree)
        )
        column = {
            "key": m.key, "label": m.label, "role": "measure", "type": "number", "unit": m.unit, "additive": additive,
        }  # fmt: skip
        if m.indicator:
            column |= {
                "indicator": m.indicator.slug,
                "indicator_kind": m.indicator.kind,
                "version": m.indicator.version,
                "direction": m.indicator.direction,
            }
        columns.append(column)
    return columns


def _late(resolved: Resolved) -> bool:
    """True when the last refresh is older than expected, with a quarter of the interval as slack."""
    refreshed = resolved.dataset.last_refresh_at
    return bool(refreshed and utcnow() - refreshed > timedelta(hours=resolved.dataset.expected_refresh_hours * 1.25))


def run_plan(ctx: QueryContext, plan: QueryPlan, row_limit: int | None = None) -> dict:
    """Runs a plan and returns columns, rows and the facts needed to verify them."""
    started = time.perf_counter()
    try:
        resolved = resolve(plan, ctx.catalog, ctx.policy, today=ctx.today, fiscal_start=ctx.fiscal_start)
    except NoDataAccess:
        _log(ctx, None, "", started, 0, outcome="no_data_access")
        raise
    limit = row_limit or plan.limit
    connector = connector_for(resolved.connection)
    query = connector.compile(resolved, limit + 1)
    fingerprint = json.dumps(
        [
            resolved.connection.id,
            query.text,
            [str(p) for p in query.params],
            ctx.policy.signature,
            [(d["slug"], d["version"]) for d in resolved.definitions],
        ]
    )
    base_key = hashlib.sha256(fingerprint.encode()).hexdigest()
    refreshed = resolved.dataset.last_refresh_at
    key, stale_key = f"q:{base_key}:{refreshed.isoformat() if refreshed else ''}", f"stale:{base_key}"

    found = None if ctx.refresh or row_limit else cache().get(key)
    if found:
        _log(ctx, resolved, query.text, started, len(found["rows"]), cached=True)
        return {**found, "meta": {**found["meta"], "cached": True, "excluded_filters": resolved.excluded, "late": _late(resolved)}}

    try:
        with breaker.guard(resolved.connection.id):
            handle = connector.execute(query, Limits(limit + 1, get_settings().query_timeout_seconds))
    except SourceUnavailable:
        _log(ctx, resolved, query.text, started, 0, outcome="source_unavailable")
        stale = cache().get(stale_key)
        if stale:
            stale["meta"] |= {"stale": True, "cached": True}
            return stale
        raise
    except AppError as error:
        _log(ctx, resolved, query.text, started, 0, outcome=error.code)
        raise

    rows, groups = [], []
    grains = {d.key: d.grain for d in resolved.dimensions if d.grain}
    for row in handle.rows[:limit]:
        groups.append(int(row.pop(GROUP_SIZE, 0) or 0))
        for name, grain in grains.items():
            value = row.get(name)
            if isinstance(value, str) and value.count("-") == 2:
                value = date.fromisoformat(value[:10])
            start = read_bucket(value, grain, ctx.fiscal_start)
            row[name] = start.isoformat() if start else None
        rows.append(row)
    if not resolved.dimensions and groups and groups[0] == 0:
        rows, groups = [], []
    columns = _columns(resolved)
    result = {
        "columns": columns,
        "rows": [{c["key"]: row.get(c["key"]) for c in columns} for row in rows],
        "meta": {
            "source": resolved.connection.name,
            "connection_id": resolved.connection.id,
            "dataset": resolved.dataset.label,
            "dataset_id": resolved.dataset.id,
            "dataset_path": resolved.dataset.path,
            "sensitivity": resolved.dataset.sensitivity,
            "as_of": refreshed.isoformat() if refreshed else None,
            "period": {"start": resolved.start.isoformat(), "end": resolved.end.isoformat()} if resolved.start else None,
            "definitions": resolved.definitions,
            "excluded_filters": resolved.excluded,
            "truncated": len(handle.rows) > limit,
            "row_limit": limit,
            "group_sizes": groups,
            "query": {"language": query.language, "text": query.text},
            "row_rules": sorted({f.label for f in resolved.filters if f.from_policy}),
            "cached": False,
            "stale": False,
            "late": _late(resolved),
        },
    }
    if not row_limit:
        cache().put(key, result, get_settings().cache_ttl_seconds)
        cache().put(stale_key, result, STALE_SECONDS)
    _log(ctx, resolved, query.text, started, len(rows))
    return result


def run_rows(ctx: QueryContext, plan: QueryPlan, limit: int = ROWS_ON_SCREEN) -> dict:
    """Underlying rows for a tile. Masked fields are listed but their values never leave the source."""
    started = time.perf_counter()
    resolved = resolve(plan, ctx.catalog, ctx.policy, today=ctx.today, fiscal_start=ctx.fiscal_start)
    fields = [f for f in resolved.dataset.fields if not f.removed]
    visible = [f for f in fields if f.id not in ctx.policy.masked]
    connector = connector_for(resolved.connection)
    query = connector.compile_rows(resolved, [Ref("t0", f) for f in visible], limit + 1)
    with breaker.guard(resolved.connection.id):
        handle = connector.execute(query, Limits(limit + 1, get_settings().query_timeout_seconds))
    _log(ctx, resolved, query.text, started, min(len(handle.rows), limit))
    return {
        "columns": [
            {"key": f.path, "label": f.label, "type": f.data_type, "masked": f.id in ctx.policy.masked}
            for f in fields
        ],
        "rows": [{f.path: row.get(f"c{i}") for i, f in enumerate(visible)} for row in handle.rows[:limit]],
        "truncated": len(handle.rows) > limit,
        "limit": limit,
    }


# --- Indicator status -------------------------------------------------------


def pick_target(indicator, period_day: date, dimension_values: dict | None = None):
    """Most specific target that is valid on a day. Targets for one plant beat the general one."""
    day, best, best_score = period_day.isoformat(), None, -1
    for target in indicator.targets:
        if (target.valid_from and day < target.valid_from) or (target.valid_to and day > target.valid_to):
            continue
        score = 1 if target.valid_from or target.valid_to else 0
        if target.dimension:
            if (dimension_values or {}).get(target.dimension) != target.dimension_value:
                continue
            score += 2
        if score > best_score:
            best, best_score = target, score
    return best


def status_for(value: float | None, target, direction: str) -> str:
    if value is None or target is None:
        return "none"
    if direction == "lower":
        return "on_target" if value <= target.target else "watch" if value <= target.critical else "critical"
    return "on_target" if value >= target.target else "watch" if value >= target.critical else "critical"


def _single_scope(plan: QueryPlan) -> dict:
    """Dimensions fixed to one value by a filter, used to choose a target for one plant."""
    scope = {}
    for item in plan.filters:
        values = item.value if isinstance(item.value, list) else [item.value]
        if item.op in ("eq", "in") and len(values) == 1:
            scope[item.term] = values[0]
    return scope


def run_card(ctx: QueryContext, plan: QueryPlan) -> dict:
    """One indicator for the period, with target, status and change from the period before.

    Results that grow with time, such as hours, are judged as an average for each period of the
    indicator's grain, because their limits are set for one period.
    """
    if len(plan.measures) != 1:
        raise PlanError("A card shows one measure")
    measure = plan.measures[0]
    plan = plan.model_copy(update={"dimensions": [], "sort": [], "limit": 1})
    if measure.term:
        result = run_plan(ctx, plan)
        value = result["rows"][0][measure.term] if result["rows"] else None
        return {**result, "card": {"value": value, "status": "none", "basis": "Total for the period"}}

    indicator = ctx.catalog.indicator(measure.indicator, measure.version)
    tree = formula.parse(indicator.formula)
    averaged = {s for s in formula.terms(tree) if (ctx.catalog.term(s).aggregation or "sum") not in ("sum", "count")}
    grows = formula.grows_with_period(tree, averaged)
    result, value, basis = _card_value(ctx, plan, indicator, grows)
    previous = None
    if plan.period:
        earlier = previous_period(plan.period, ctx.today, ctx.fiscal_start)
        _, previous, _ = _card_value(ctx, plan.model_copy(update={"period": earlier}), indicator, grows)
        last_day = period_bounds(plan.period, ctx.today, ctx.fiscal_start)[1]
        judged = min(ctx.today, next_period(last_day, "day", -1))
    else:
        judged = ctx.today
    target = pick_target(indicator, judged, _single_scope(plan))
    return {
        **result,
        "card": {
            "value": value,
            "previous": previous,
            "status": status_for(value, target, indicator.direction),
            "target": target.target if target else None,
            "critical": target.critical if target else None,
            "distance": round(target.critical - value, 6) if target and value is not None else None,
            "basis": basis,
        },
    }


def _card_value(ctx: QueryContext, plan: QueryPlan, indicator, grows: bool):
    if not grows or not plan.period:
        result = run_plan(ctx, plan)
        value = result["rows"][0][indicator.slug] if result["rows"] else None
        return result, value, "For all dates" if not plan.period else "For the whole period"
    result = run_plan(ctx, plan.model_copy(update={"dimensions": [indicator.grain], "limit": 1000}))
    current = period_start(ctx.today, indicator.grain, ctx.fiscal_start).isoformat()
    points = [r for r in result["rows"] if r[indicator.grain] != current] or result["rows"]
    values = [r[indicator.slug] for r in points if r[indicator.slug] is not None]
    value = sum(values) / len(values) if values else None
    return result, value, f"Average for each {indicator.grain}, {len(values)} complete"


def latest_complete(ctx: QueryContext, indicator, periods: int = 12) -> dict:
    """Values for recent periods at the indicator's own grain, used by previews and alerts."""
    plan = QueryPlan(
        measures=[Measure(indicator=indicator.slug, version=indicator.version)],
        dimensions=[indicator.grain],
        period=Period(last=periods + 1, unit=indicator.grain),
        limit=1000,
    )
    result = run_plan(ctx, plan)
    current = period_start(ctx.today, indicator.grain, ctx.fiscal_start).isoformat()
    result["rows"] = [r for r in result["rows"] if r[indicator.grain] != current][-periods:]
    return result


def filter_choices(ctx: QueryContext, term: str, search: str = "") -> list:
    """Values a person can filter by. Row rules apply, so nobody learns names they cannot see."""
    if term in GRAINS:
        raise PlanError("Use the period filter for dates")
    plan = QueryPlan(
        dimensions=[term], limit=500, filters=[{"term": term, "op": "contains", "value": search}] if search else []
    )
    return [r[term] for r in run_plan(ctx, plan)["rows"] if r[term] is not None]
