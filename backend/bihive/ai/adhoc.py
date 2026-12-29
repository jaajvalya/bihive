"""Ad hoc reports: free text to a form the person can check, then a form to a report."""

import re
import time

from pydantic import BaseModel, ConfigDict, Field

from ..engine import formula
from ..engine.execute import QueryContext
from ..engine.plan import GRAINS, Filter, Period, QueryPlan
from ..engine.resolve import resolve
from ..errors import AppError, PlanError
from ..services.generate import measure, place, tile, try_tile
from . import insights, provider
from .matching import closest, find_grain, find_period, find_terms, find_values


class ReportForm(BaseModel):
    model_config = ConfigDict(extra="forbid")
    measures: list[str] = Field(min_length=1, max_length=5)
    breakdowns: list[str] = Field(default_factory=list, max_length=2)
    period: Period = Period(last=12, unit="month")
    compare: bool = False
    filters: list[Filter] = Field(default_factory=list, max_length=20)
    chart: str = "auto"


SCHEMA = {
    "type": "object", "additionalProperties": False, "required": ["measures", "breakdowns", "period", "compare", "filters"],
    "properties": {
        "measures": {"type": "array", "maxItems": 5, "items": {"type": "string"}},
        "breakdowns": {"type": "array", "maxItems": 2, "items": {"type": "string"}},
        "period": {
            "type": "object", "additionalProperties": False, "required": ["last", "unit"],
            "properties": {"last": {"type": "integer", "minimum": 1, "maximum": 120}, "unit": {"enum": list(GRAINS)}},
        },
        "compare": {"type": "boolean"},
        "filters": {"type": "array", "maxItems": 10, "items": {
            "type": "object", "additionalProperties": False, "required": ["term", "values"],
            "properties": {"term": {"type": "string"}, "values": {"type": "array", "items": {"type": "string"}}},
        }},
    },
}  # fmt: skip


def read_request(ctx: QueryContext, text: str) -> dict:
    """Fills in the form. Unclear parts come back as notes and choices, never as a silent guess."""
    provider.ensure_allowed(ctx.db, ctx.user, "adhoc")
    started, catalog = time.perf_counter(), ctx.catalog
    measures = {*catalog.indicators, *(s for s, t in catalog.terms.items() if t.kind == "measure")}
    dimensions = {s for s, t in catalog.terms.items() if t.kind == "dimension"}

    def check(data):
        named = {f["term"] for f in data["filters"]}
        if set(data["measures"]) - measures or (set(data["breakdowns"]) - dimensions - set(GRAINS)) or named - dimensions:
            raise ValueError("The answer uses a slug that is not in the context")

    context = {
        "request": text,
        "measures": [{"slug": s, "name": catalog.label(s)} for s in sorted(measures)],
        "breakdowns": [{"slug": s, "name": catalog.label(s)} for s in sorted(dimensions)] + list(GRAINS),
    }
    answer = provider.complete(ctx.db, ctx.user, "adhoc", "Fill in the report form from the request.", context, SCHEMA, check, small=True)
    if answer:
        data = answer[0]
        form = {**data, "filters": [{"term": f["term"], "op": "in", "value": f["values"]} for f in data["filters"]]}
        return {"form": form, "notes": [], "choices": [] if form["measures"] else closest(ctx, text), "engine": answer[1]}

    found = find_terms(ctx, text)
    chosen = list(dict.fromkeys(m.slug for m in found if m.kind in ("indicator", "measure")))[:5]
    broken = [m for m in found if m.kind == "dimension"]
    lowered = text.lower()
    breakdowns = []
    for match in broken:
        before = lowered[max(0, match.start - 14) : match.start]
        after = lowered[match.end : match.end + 4]
        # "Plant B" names a value. "by plant" names a breakdown.
        if re.search(r"\b(by|per|each|every|across|and|for each|which)\s+(the\s+)?$", before) or not re.match(r"\s[a-z0-9]\b", after):
            breakdowns.append(match.slug)
    grain = find_grain(text)
    breakdowns = list(dict.fromkeys(([grain] if grain else []) + breakdowns))[:2]
    period = find_period(text, ctx.today, ctx.fiscal_start)
    notes = [] if period else ["No period was given, so the last 12 months are used."]
    filters = []
    if chosen:
        base = _usable_dimensions(ctx, chosen, dimensions)
        filters = find_values(ctx, text, base)
        dropped = [b for b in breakdowns if b not in GRAINS and b not in base]
        if dropped:
            notes.append(f"{catalog.label(chosen[0])} cannot be broken down by {', '.join(catalog.label(d) for d in dropped)}.")
        breakdowns = [b for b in breakdowns if b not in dropped]
        if not breakdowns:
            breakdowns = ["month"]
            notes.append("No breakdown was given, so results are shown by month.")
    provider.record(ctx.db, ctx.user, "adhoc", provider.BUILT_IN, "success" if chosen else "unclear", started)
    return {
        "form": {
            "measures": chosen, "breakdowns": breakdowns, "period": period or {"last": 12, "unit": "month"},
            "compare": bool(re.search(r"\b(compare|compared|versus|vs|against last|than last)\b", lowered)), "filters": filters,
        },
        "notes": notes,
        "choices": [] if chosen else closest(ctx, text),
        "engine": provider.BUILT_IN,
    }  # fmt: skip


def _usable_dimensions(ctx: QueryContext, measures: list[str], dimensions: set[str]) -> list[str]:
    try:
        plan = QueryPlan(measures=[measure(s, ctx.catalog) for s in measures])
        base = resolve(plan, ctx.catalog, ctx.policy, today=ctx.today, fiscal_start=ctx.fiscal_start).dataset
    except AppError:
        return []
    found = {s: ctx.catalog.field_for(s, base) for s in sorted(dimensions)}
    return [s for s, f in found.items() if f and f[0].id not in ctx.policy.masked]


def title_for(form: ReportForm, ctx: QueryContext) -> str:
    names = " and ".join(ctx.catalog.label(s) for s in form.measures[:2])
    by = " and ".join(ctx.catalog.label(b).lower() for b in form.breakdowns)
    return f"{names} by {by}" if by else names


def tiles_for(form: ReportForm, ctx: QueryContext) -> list[dict]:
    """Definition versions are pinned, so a saved report keeps the meaning it was made with."""
    catalog = ctx.catalog

    def pinned(slug):
        item = catalog.indicators.get(slug)
        return {"indicator": slug, "version": item.version} if item else {"term": slug}

    chosen = [pinned(s) for s in form.measures]
    common = {"period": form.period.model_dump(mode="json", exclude_none=True), "filters": [f.model_dump(mode="json") for f in form.filters]}
    tiles = [tile(catalog.label(s), "card", [m], w=3, h=2, **common) for s, m in zip(form.measures[:4], chosen, strict=False)]
    times = [b for b in form.breakdowns if b in GRAINS]
    groups = [b for b in form.breakdowns if b not in GRAINS]
    units = {_unit(ctx, s) for s in form.measures}
    # Measures with different units get their own charts, because one axis would mislead.
    together = [(form.measures, chosen)] if len(units) == 1 else [([s], [m]) for s, m in zip(form.measures, chosen, strict=True)]
    for slugs, used in together:
        name = " and ".join(catalog.label(s) for s in slugs)
        additive = all(_additive(ctx, s) for s in slugs)
        for dimensions, chart in _charts(times, groups, len(slugs) > 1, additive):
            by = " and ".join(catalog.label(d).lower() for d in dimensions)
            picked = form.chart if form.chart != "auto" and len(dimensions) == len(form.breakdowns) else chart
            tiles.append(tile(f"{name} by {by}", picked, used, dimensions, w=12 if len(dimensions) > 1 else 6, **common))
    if form.breakdowns:
        tiles.append(tile("Figures", "table", chosen, form.breakdowns, w=12, h=5, **common))
    return place(tiles)


def _charts(times: list[str], groups: list[str], several: bool, additive: bool):
    if times and groups:
        both = [times[0], groups[0]]
        yield both, "table" if several else "stacked_bar" if additive else "line"
    elif times:
        yield times[:1], "line"
    elif len(groups) == 2:
        yield groups, "table" if several else "heatmap"
    elif groups:
        yield groups, "bar"


def _unit(ctx: QueryContext, slug: str) -> str:
    return ctx.catalog.indicators[slug].unit if slug in ctx.catalog.indicators else ctx.catalog.term(slug).unit


def _additive(ctx: QueryContext, slug: str) -> bool:
    if slug in ctx.catalog.indicators:
        return formula.is_additive(formula.parse(ctx.catalog.indicators[slug].formula))
    return ctx.catalog.term(slug).aggregation in ("sum", "count")


def build_report(ctx: QueryContext, form: ReportForm, currency: str) -> dict:
    """Runs the report once to prove it works and to write the summary."""
    tiles = tiles_for(form, ctx)
    kept, results = [], []
    for item in tiles:
        result = try_tile(ctx, item)
        if result:
            kept.append(item)
            results.append(result)
    if not kept:
        # Surfaces the real reason when the plan itself is wrong, and otherwise explains the empty result.
        plan = QueryPlan.model_validate(tiles[-1]["plan"])
        resolve(plan, ctx.catalog, ctx.policy, today=ctx.today, fiscal_start=ctx.fiscal_start)
        raise PlanError(explain_empty(form))
    try:
        summary = insights.write(ctx, results, currency)
    except AppError as error:
        summary = {"sentences": [], "facts": [], "engine": "", "note": error.detail}
    return {"tiles": place(kept), "summary": summary}


def explain_empty(form: ReportForm) -> str:
    if form.filters:
        return "No data for these filters. Try a longer period or clear a filter."
    return "No data for this period. Try a longer period."
