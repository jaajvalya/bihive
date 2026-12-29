"""Builds tiles from indicators and terms by rule: cards, trends and breakdowns on a 12-column grid."""

from ..engine import formula
from ..engine.execute import QueryContext, run_card, run_plan
from ..engine.plan import QueryPlan
from ..engine.resolve import Catalog
from ..errors import AppError

CHARTS = ("card", "line", "bar", "stacked_bar", "area", "scatter", "heatmap", "table", "pivot", "text")
DEFAULT_PERIOD = {"last": 12, "unit": "month"}
TRENDS = ("line", "area", "bar")


def measure(slug: str, catalog: Catalog) -> dict:
    return {"indicator": slug} if slug in catalog.indicators else {"term": slug}


def tile(title: str, chart: str, measures: list[dict], dimensions: list[str] = (), w: int = 6, h: int = 4, **plan) -> dict:
    options = plan.pop("options", {})
    return {
        "title": title, "chart": chart, "w": w, "h": h, "options": options,
        "plan": {"measures": measures, "dimensions": list(dimensions), "period": plan.pop("period", DEFAULT_PERIOD), **plan},
    }  # fmt: skip


def place(tiles: list[dict]) -> list[dict]:
    """Flows tiles left to right in rows and stretches the last tile of a row to the edge."""
    x = y = row_height = 0
    row: list[dict] = []

    def close():
        if row and row[-1]["chart"] != "card":
            row[-1]["w"] += 12 - (row[-1]["x"] + row[-1]["w"])

    for item in tiles:
        if x + item["w"] > 12 or (row and row[0]["h"] != item["h"]):
            close()
            x, y, row_height, row = 0, y + row_height, 0, []
        item["x"], item["y"] = x, y
        row.append(item)
        x += item["w"]
        row_height = max(row_height, item["h"])
    close()
    return tiles


def breakdown_for(slug: str, catalog: Catalog) -> str | None:
    """The first breakdown the indicator lists that its dataset can use."""
    indicator = catalog.indicators.get(slug)
    options = list(indicator.breakdowns or []) if indicator else []
    needed = formula.terms(formula.parse(indicator.formula)) if indicator else [slug]
    for _, dataset in catalog.mapped_fields(needed[0]):
        for option in options:
            if option in catalog.terms and catalog.field_for(option, dataset):
                return option
    return None


def tiles_for_indicators(slugs: list[str], catalog: Catalog, trend_chart: str = "line") -> list[dict]:
    """A card, a trend and a breakdown for each selected indicator."""
    cards, details = [], []
    for slug in slugs:
        indicator = catalog.indicator(slug)
        used = [{"indicator": slug}]
        cards.append(tile(indicator.name, "card", used, w=3, h=2))
        details.append(tile(f"{indicator.name} by {indicator.grain}", trend_chart, used, [indicator.grain], w=7))
        option = breakdown_for(slug, catalog)
        if option:
            label = catalog.label(option).lower()
            details.append(tile(f"{indicator.name} by {label}", "bar", used, [option], w=5))
        else:
            details[-1]["w"] = 12
    return place(cards + details)


def try_tile(ctx: QueryContext, item: dict) -> dict | None:
    """Runs a tile and returns its result, or None when it fails or has nothing to show."""
    try:
        plan = QueryPlan.model_validate(item["plan"])
        result = run_card(ctx, plan) if item["chart"] == "card" else run_plan(ctx, plan)
    except (AppError, ValueError):
        return None
    keys = [c["key"] for c in result["columns"] if c["role"] == "measure"]
    return result if any(r.get(k) is not None for r in result["rows"] for k in keys) else None
