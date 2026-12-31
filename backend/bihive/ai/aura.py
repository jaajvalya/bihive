"""Ask Aura: a question in plain words, answered from a governed query."""

import re

from ..engine.execute import QueryContext, run_card, run_plan
from ..engine.plan import QueryPlan
from ..errors import AiUnavailable, AppError
from ..format import format_value
from ..services.generate import measure
from ..services.settings import get_setting
from . import insights, provider
from .adhoc import ReportForm, read_request

ASK = re.compile(r"\b(what is|what's|what does|how is|define|meaning of)\b", re.I)
STATUS = {"watch": "on watch", "critical": "critical", "on_target": "on target"}


def answer(ctx: QueryContext, text: str) -> dict:
    """Reads the question, runs the query, and replies only with figures the query returned."""
    try:
        read = read_request(ctx, text)
    except AiUnavailable as error:
        return _reply(error.detail, provider.BUILT_IN)

    form = read["form"]
    if not form["measures"]:
        choices = read["choices"][:6]
        names = ", ".join(item["label"] for item in choices)
        reply = "I could not tell which number you mean."
        if names:
            reply += f" Did you mean {names}?"
        else:
            reply += " Name a KPI, a KRI, or a measure."
        return _reply(reply, read["engine"], choices=choices, notes=read["notes"])

    try:
        checked = ReportForm.model_validate(form)
        return _from_query(ctx, text, checked, read)
    except AppError as error:
        return _reply(error.detail, read["engine"], notes=read["notes"], form=form)


def _from_query(ctx: QueryContext, text: str, form: ReportForm, read: dict) -> dict:
    currency = get_setting(ctx.db, "currency")
    catalog = ctx.catalog
    lines = []
    if len(form.measures) == 1 and ASK.search(text):
        item = catalog.indicators.get(form.measures[0])
        if item and item.description:
            lines.append(item.description)

    results = []
    for slug in form.measures:
        plan = QueryPlan(measures=[measure(slug, catalog)], filters=form.filters, period=form.period)
        card = run_card(ctx, plan)
        results.append(card)
        lines.append(_card_line(catalog.label(slug), card, form, currency))

    table = None
    if form.breakdowns:
        plan = QueryPlan(
            measures=[measure(slug, catalog) for slug in form.measures],
            dimensions=form.breakdowns,
            filters=form.filters,
            period=form.period,
            limit=8,
        )
        found = run_plan(ctx, plan, row_limit=8)
        results.append(found)
        table = {"columns": found["columns"], "rows": found["rows"], "more": bool(found.get("meta", {}).get("truncated"))}

    try:
        written = insights.write(ctx, results, currency)
        for sentence in written["sentences"]:
            if sentence not in lines and not sentence.startswith("No notable"):
                lines.append(sentence)
        engine = written["engine"] if written["engine"] != provider.BUILT_IN else read["engine"]
    except AiUnavailable:
        engine = read["engine"]

    link = None
    if len(form.measures) == 1 and form.measures[0] in catalog.indicators:
        link = f"/indicators/{catalog.indicators[form.measures[0]].key}"
    return {
        "reply": " ".join(lines),
        "engine": engine,
        "notes": read["notes"],
        "choices": [],
        "form": form.model_dump(mode="json", exclude_none=True),
        "table": table,
        "link": link,
    }


def _card_line(name: str, card: dict, form: ReportForm, currency: str) -> str:
    column = next(c for c in card["columns"] if c["role"] == "measure")
    value = card["card"]["value"]
    if value is None:
        return f"There is no {name} for {_period(form)}."
    shown = format_value(value, column.get("unit", ""), currency)
    line = f"{name} is {shown} for {_period(form)}"
    if form.filters:
        bits = []
        for item in form.filters:
            values = item.value if isinstance(item.value, list) else [item.value]
            bits.append(", ".join(str(v) for v in values))
        line += " for " + "; ".join(bits)
    line += "."
    target = card["card"].get("target")
    if target is not None:
        line += f" The target is {format_value(target, column.get('unit', ''), currency)}."
    status = STATUS.get(card["card"].get("status", "none"))
    if status and status != "on target":
        line += f" It is {status}."
    elif status == "on target":
        line += " It is on target."
    return line


def _period(form: ReportForm) -> str:
    period = form.period
    if period.last:
        unit = period.unit if period.last == 1 else f"{period.unit}s"
        return f"the last {period.last} {unit}"
    return "the chosen dates"


def _reply(text: str, engine: str, choices=None, notes=None, form=None) -> dict:
    return {"reply": text, "engine": engine, "notes": notes or [], "choices": choices or [], "form": form, "table": None, "link": None}
