"""Recommends dashboards and reports for a dataset.

Rules turn the profile and glossary into candidates. A configured model may group them differently.
Every tile is run before it is offered, and access rules apply as for any other query.
"""

import statistics
import time

from sqlalchemy import func, select

from ..engine import formula
from ..engine.execute import QueryContext
from ..models import Dataset, Recommendation
from ..services.generate import DEFAULT_PERIOD, measure, place, tile, try_tile
from . import provider

SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["dashboards"],
    "properties": {
        "dashboards": {
            "type": "array", "minItems": 3, "maxItems": 5,
            "items": {
                "type": "object", "additionalProperties": False,
                "required": ["title", "question", "reason", "tiles"],
                "properties": {
                    "title": {"type": "string", "maxLength": 80},
                    "question": {"type": "string", "maxLength": 200},
                    "reason": {"type": "string", "maxLength": 400},
                    "tiles": {
                        "type": "array", "minItems": 2, "maxItems": 8,
                        "items": {
                            "type": "object", "additionalProperties": False,
                            "required": ["title", "chart", "measures", "dimensions"],
                            "properties": {
                                "title": {"type": "string", "maxLength": 100},
                                "chart": {"enum": ["card", "line", "bar", "stacked_bar", "area", "heatmap", "table", "pivot"]},
                                "measures": {"type": "array", "minItems": 1, "maxItems": 4, "items": {"type": "string"}},
                                "dimensions": {"type": "array", "maxItems": 2, "items": {"type": "string"}},
                            },
                        },
                    },
                },
            },
        }
    },
}  # fmt: skip


def candidates(ctx: QueryContext, dataset: Dataset) -> dict:
    """Approved items that work on this dataset and that this person may read."""
    catalog, masked = ctx.catalog, ctx.policy.masked

    def usable(slug: str, join: bool) -> bool:
        found = catalog.field_for(slug, dataset, allow_join=join)
        return bool(found) and found[0].id not in masked

    measures = [t for t in catalog.terms.values() if t.kind == "measure" and usable(t.slug, False)]
    indicators = [
        i for i in catalog.indicators.values()
        if all(s in catalog.terms and usable(s, False) for s in formula.terms(formula.parse(i.formula)))
    ]  # fmt: skip
    dimensions = []
    for term in catalog.terms.values():
        if term.kind != "dimension" or not usable(term.slug, True):
            continue
        field = catalog.field_for(term.slug, dataset)[0]
        distinct = (field.profile or {}).get("distinct") or 0
        if distinct > 1 or not field.profile:
            dimensions.append((term, distinct))
    # Breakdowns with a handful of values read best in charts.
    dimensions.sort(key=lambda d: (not 2 <= d[1] <= 12, d[1]))
    return {
        "measures": measures, "indicators": indicators, "dimensions": [d[0] for d in dimensions],
        "has_time": bool(dataset.time_field_path),
    }  # fmt: skip


def _rule_boards(ctx: QueryContext, dataset: Dataset, found: dict) -> list[dict]:
    catalog = ctx.catalog
    dims = [t.slug for t in found["dimensions"]]
    ranked = sorted(found["indicators"], key=lambda i: (not i.targets, i.name))
    slugs = [i.slug for i in ranked] or [t.slug for t in found["measures"]]
    if not slugs:
        return []
    name = catalog.label
    timed = found["has_time"]
    period = DEFAULT_PERIOD if timed else None
    boards = []

    def m(slug):
        return [measure(slug, catalog)]

    lead = slugs[:4]
    tiles = [tile(name(s), "card", m(s), w=3, h=2, period=period) for s in lead]
    if timed:
        tiles += [tile(f"{name(s)} by month", "line", m(s), ["month"]) for s in lead[:2]]
    if dims:
        tiles += [tile(f"{name(s)} by {name(dims[0]).lower()}", "bar", m(s), [dims[0]], period=period) for s in lead[:2]]
    boards.append({
        "title": f"{dataset.label}: overview",
        "question": f"How are {_listing([name(s) for s in lead[:3]])} doing, and are they improving?",
        "reason": f"{len(lead)} approved measures come from this dataset, so one page can show level, trend and spread.",
        "tiles": tiles,
    })  # fmt: skip

    risky = [i.slug for i in ranked if i.direction == "lower" and i.kind == "KRI"]
    risky += [i.slug for i in ranked if i.direction == "lower" and i.slug not in risky]
    focus = (risky or slugs)[0]
    if dims:
        tiles = [tile(name(focus), "card", m(focus), w=3, h=2, period=period)]
        tiles += [tile(f"{name(focus)} by {name(d).lower()}", "bar", m(focus), [d], period=period) for d in dims[:2]]
        if timed:
            tiles.append(tile(f"{name(focus)}: {name(dims[0]).lower()} by month", "heatmap", m(focus), [dims[0], "month"], w=12))
        elif len(dims) > 1:
            tiles.append(tile(f"{name(focus)}: detail", "heatmap", m(focus), dims[:2], w=12, period=period))
        boards.append({
            "title": f"Where {name(focus).lower()} concentrates",
            "question": f"Which {_listing([name(d).lower() for d in dims[:2]], 'or')} needs attention first?",
            "reason": f"{name(focus)} can be split by {len(dims)} breakdowns, which helps to find the source of a problem.",
            "tiles": tiles,
        })  # fmt: skip

    additive = [t.slug for t in found["measures"] if t.aggregation in ("sum", "count")]
    if additive and dims:
        volume = additive[0]
        tiles = [tile(name(s), "card", m(s), w=3, h=2, period=period) for s in additive[:4]]
        if timed:
            tiles.append(tile(f"{name(volume)} by month and {name(dims[0]).lower()}", "stacked_bar", m(volume), ["month", dims[0]], w=7))
        tiles.append(tile(f"{name(volume)} by {name(dims[-1]).lower()}", "bar", m(volume), [dims[-1]], w=5, period=period, limit=15))
        if len(additive) > 1:
            pair = [measure(s, catalog) for s in additive[:2]]
            tiles.append(tile(f"{name(additive[0])} against {name(additive[1]).lower()}", "table", pair, [dims[0]], w=12, period=period))
        boards.append({
            "title": f"{name(volume)}: volume and mix",
            "question": f"What makes up {name(volume).lower()}, and how is the mix changing?",
            "reason": "Totals can be added up, so the share of each group is meaningful.",
            "tiles": tiles,
        })  # fmt: skip

    table_measures = [measure(s, catalog) for s in slugs[:5]]
    if dims:
        tiles = [tile("Results by " + name(dims[0]).lower(), "table", table_measures, [dims[0]], w=12, period=period)]
        if timed:
            tiles.append(tile(f"{name(slugs[0])} by {name(dims[0]).lower()} and quarter", "pivot", m(slugs[0]), [dims[0], "quarter"], w=12))
        boards.append({
            "title": f"{dataset.label}: review report", "kind": "report",
            "question": f"What are the exact figures for each {name(dims[0]).lower()}?",
            "reason": "A table report suits a monthly review, where people compare exact numbers.",
            "tiles": tiles,
        })  # fmt: skip
    return boards


def _listing(names: list[str], word: str = "and") -> str:
    return names[0] if len(names) == 1 else ", ".join(names[:-1]) + f" {word} {names[-1]}"


def _model_boards(ctx: QueryContext, dataset: Dataset, found: dict) -> tuple[list[dict], str] | None:
    catalog = ctx.catalog
    slugs = {i.slug for i in found["indicators"]} | {t.slug for t in found["measures"]}
    dims = {t.slug for t in found["dimensions"]} | ({"week", "month", "quarter", "year"} if found["has_time"] else set())

    def check(data):
        for board in data["dashboards"]:
            for item in board["tiles"]:
                if set(item["measures"]) - slugs or set(item["dimensions"]) - dims:
                    raise ValueError("A tile uses a slug that is not in the context")

    context = {
        "dataset": {"name": dataset.label, "description": dataset.description, "grain": (dataset.profile or {}).get("grain")},
        "indicators": [{"slug": i.slug, "name": i.name, "kind": i.kind, "meaning": i.description, "good": i.direction} for i in found["indicators"]],
        "measures": [{"slug": t.slug, "name": t.name, "meaning": t.definition} for t in found["measures"]],
        "breakdowns": [{"slug": t.slug, "name": t.name} for t in found["dimensions"]],
        "time_breakdowns": sorted(dims & {"week", "month", "quarter", "year"}),
    }
    answer = provider.complete(
        ctx.db, ctx.user, "recommendations",
        "Group the measures into three to five dashboards or reports. Each answers one business question.",
        context, SCHEMA, check,
    )  # fmt: skip
    if not answer:
        return None
    period = DEFAULT_PERIOD if found["has_time"] else None
    boards = [
        {
            **{k: board[k] for k in ("title", "question", "reason")},
            "tiles": [
                tile(t["title"], t["chart"], [measure(s, catalog) for s in t["measures"]], t["dimensions"],
                     w=3 if t["chart"] == "card" else 6, h=2 if t["chart"] == "card" else 4, period=period)
                for t in sorted(board["tiles"], key=lambda t: t["chart"] != "card")
            ],
        }
        for board in answer[0]["dashboards"]
    ]  # fmt: skip
    return boards, answer[1]


def _variation(results: list[dict]) -> float:
    """How much the charts have to say: average spread of values relative to their mean, capped at 1."""
    spreads = []
    for result in results:
        for column in (c for c in result["columns"] if c["role"] == "measure"):
            values = [r[column["key"]] for r in result["rows"] if isinstance(r[column["key"]], int | float)]
            if len(values) > 2 and statistics.fmean(values):
                spreads.append(min(1.0, statistics.pstdev(values) / abs(statistics.fmean(values)) * 3))
    return statistics.fmean(spreads) if spreads else 0.0


def recommend(ctx: QueryContext, dataset: Dataset) -> list[Recommendation]:
    started = time.perf_counter()
    provider.ensure_allowed(ctx.db, ctx.user, "recommendations")
    found = candidates(ctx, dataset)
    answer = _model_boards(ctx, dataset, found)
    boards, engine = answer or ([], provider.BUILT_IN)
    checked = [b for b in (_run(ctx, board) for board in boards) if b]
    if len(checked) < 3:
        engine = provider.BUILT_IN if not checked else engine
        titles = {b["title"] for b in checked}
        checked += [b for b in (_run(ctx, board) for board in _rule_boards(ctx, dataset, found)) if b and b["title"] not in titles]
    if not answer:
        provider.record(ctx.db, ctx.user, "recommendations", provider.BUILT_IN, "success" if checked else "nothing to offer", started)

    for old in ctx.db.scalars(
        select(Recommendation).where(
            Recommendation.user_id == ctx.user.id, Recommendation.dataset_id == dataset.id, Recommendation.status == "offered"
        )
    ):
        ctx.db.delete(old)
    dismissed = set(ctx.db.scalars(select(Recommendation.title).where(Recommendation.user_id == ctx.user.id, Recommendation.status == "dismissed")))
    rate = acceptance_rate(ctx.db)
    warnings = (dataset.profile or {}).get("warnings", [])
    total = len(found["measures"]) + len(found["indicators"]) or 1
    offers = []
    for board in checked:
        if board["title"] in dismissed:
            continue
        used = {m.get("indicator") or m.get("term") for t in board["tiles"] for m in t["plan"]["measures"]}
        score = 0.35 * min(1, len(used) / min(total, 4)) + 0.25 * (1 - min(1, len(warnings) / 5))
        score += 0.3 * _variation(board.pop("results")) + 0.1 * (rate if rate is not None else 0.5)
        offers.append(
            Recommendation(
                user_id=ctx.user.id, dataset_id=dataset.id, title=board["title"], question=board["question"],
                reason=board["reason"], score=round(score, 3), engine=engine,
                content={
                    "kind": board.get("kind", "dashboard"), "tiles": place(board["tiles"]), "warnings": warnings,
                    "measures": sorted(ctx.catalog.label(s) for s in used), "dataset": dataset.label,
                },
            )
        )  # fmt: skip
    offers.sort(key=lambda r: -r.score)
    ctx.db.add_all(offers)
    ctx.db.flush()
    return offers


def _run(ctx: QueryContext, board: dict) -> dict | None:
    kept, results = [], []
    for item in board["tiles"]:
        result = try_tile(ctx, item)
        if result:
            kept.append(item)
            results.append(result)
    enough = len([t for t in kept if t["chart"] != "card"]) >= 1
    return {**board, "tiles": kept, "results": results} if enough else None


def acceptance_rate(db) -> float | None:
    rows = dict(db.execute(select(Recommendation.status, func.count()).group_by(Recommendation.status)).all())
    decided = rows.get("accepted", 0) + rows.get("dismissed", 0)
    return rows.get("accepted", 0) / decided if decided else None
