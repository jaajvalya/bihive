"""Turns one typed instruction into a list of proposed changes. Nothing here saves anything."""

import re
import time

from sqlalchemy import select

from ..engine.execute import QueryContext
from ..engine.plan import GRAINS
from ..models import Dashboard
from ..services.generate import CHARTS
from . import provider
from .matching import MONTHS, NUMBER, ambiguous, closest, find_terms, read_number, start_from

SUPPORTED = (
    "Instructions can change KPIs, KRIs, targets and thresholds, dashboards, filters, schedules, glossary drafts "
    "and display rules such as currency."
)
FORBIDDEN = re.compile(
    r"\b(user|users|role|roles|permission|permissions|access polic(?:y|ies)|row rule|mask|unmask|connection|connector|"
    r"password|secret|credential|token|admin rights|log retention|audit log)\b",
    re.I,
)
VERBS = "set|turn|add|remove|delete|create|make|change|show|use|define|send|schedule|mark|update|include|put|email|display"
CURRENCIES = {
    "us dollar": "USD", "dollar": "USD", "usd": "USD", "euro": "EUR", "eur": "EUR", "pound": "GBP", "gbp": "GBP",
    "rupee": "INR", "inr": "INR", "peso": "MXN", "mxn": "MXN", "real": "BRL", "brl": "BRL", "cad": "CAD",
}  # fmt: skip
CHART_WORDS = {"stacked bar": "stacked_bar", "bar": "bar", "line": "line", "area": "area", "card": "card",
               "table": "table", "heatmap": "heatmap", "heat map": "heatmap", "pivot": "pivot"}  # fmt: skip
WEEKDAYS = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]

_TEXT = {"type": ["string", "null"]}
_CHANGE = {
    "type": "object", "additionalProperties": False, "required": ["op"],
    "properties": {
        "op": {"enum": ["set_target", "add_tile", "remove_tile", "add_filter", "create_dashboard", "create_indicator",
                        "draft_term", "create_schedule", "set_rule"]},
        "indicator": _TEXT, "target": {"type": ["number", "null"]}, "critical": {"type": ["number", "null"]},
        "dimension": _TEXT, "dimension_value": _TEXT, "valid_from": _TEXT, "dashboard": _TEXT, "chart": _TEXT,
        "tile": _TEXT, "term": _TEXT, "name": _TEXT, "definition": _TEXT, "domain": _TEXT, "formula": _TEXT,
        "kind": _TEXT, "unit": _TEXT, "direction": _TEXT, "frequency": _TEXT, "at_time": _TEXT, "weekday": {"type": ["integer", "null"]},
        "format": _TEXT, "rule": _TEXT, "value": _TEXT, "scope": _TEXT,
        "indicators": {"type": ["array", "null"], "items": {"type": "string"}},
    },
}  # fmt: skip
SCHEMA = {
    "type": "object", "additionalProperties": False, "required": ["changes", "unclear"],
    "properties": {
        "changes": {"type": "array", "maxItems": 12, "items": _CHANGE},
        "unclear": {"type": "array", "maxItems": 5, "items": {"type": "string"}},
    },
}  # fmt: skip


class Reading:
    def __init__(self):
        self.changes: list[dict] = []
        self.questions: list[dict] = []
        self.problems: list[str] = []


def split_clauses(text: str) -> list[str]:
    parts = re.split(
        rf"\s*(?:;|\.\s+|\.$|,\s*(?:and\s+)?(?:then\s+)?(?=(?:{VERBS})\b)|\s+and\s+(?:then\s+)?(?=(?:{VERBS})\b))\s*",
        text.strip(), flags=re.I,
    )  # fmt: skip
    return [p.strip(" ,") for p in parts if p and p.strip(" ,")]


def visible_dashboards(ctx: QueryContext) -> list[Dashboard]:
    from ..services.content import can_view

    return [d for d in ctx.db.scalars(select(Dashboard).order_by(Dashboard.name)) if can_view(ctx.db, ctx.user, d)]


def interpret(ctx: QueryContext, text: str, choices: dict[str, str]) -> tuple[Reading, str]:
    """`choices` holds answers to earlier questions, as {phrase: slug}."""
    provider.ensure_allowed(ctx.db, ctx.user, "instructions")
    started, reading = time.perf_counter(), Reading()
    if FORBIDDEN.search(re.sub(r"\bfor all users\b", "for everyone", text, flags=re.I)):
        reading.problems.append(
            "Instructions cannot manage users, roles, access policies, connections, secrets or logs. "
            "A Platform Admin does that in Admin."
        )
        provider.record(ctx.db, ctx.user, "instructions", provider.BUILT_IN, "refused", started)
        return reading, provider.BUILT_IN
    boards = visible_dashboards(ctx)
    answer = _ask_model(ctx, text, choices, boards)
    if answer:
        data, model = answer
        reading.changes = [{k: v for k, v in c.items() if v is not None} for c in data["changes"]]
        reading.questions = [q for q in (_question(ctx, phrase) for phrase in data["unclear"]) if q]
        if not reading.changes and not reading.questions:
            reading.problems.append(f"This request is not supported. {SUPPORTED}")
        return reading, model
    _by_rules(ctx, text, choices, boards, reading)
    provider.record(ctx.db, ctx.user, "instructions", provider.BUILT_IN, "success" if reading.changes else "unclear", started)
    return reading, provider.BUILT_IN


def _ask_model(ctx: QueryContext, text: str, choices: dict, boards: list[Dashboard]):
    catalog = ctx.catalog
    ids = {d.id for d in boards}

    def check(data):
        for change in data["changes"]:
            for name in ("indicator",):
                if change.get(name) and change[name] not in catalog.indicators:
                    raise ValueError(f"{change[name]} is not an indicator slug in the context")
            if change.get("term") and change["term"] not in catalog.terms:
                raise ValueError(f"{change['term']} is not a term slug in the context")
            if change.get("dashboard") and change["dashboard"] not in ids:
                raise ValueError("A dashboard id is not in the context")
            if set(change.get("indicators") or []) - set(catalog.indicators):
                raise ValueError("An indicator slug is not in the context")

    context = {
        "instruction": text,
        "answers": choices,
        "today": ctx.today.isoformat(),
        "indicators": [{"slug": i.slug, "name": i.name, "unit": i.unit, "good": i.direction} for i in catalog.indicators.values()],
        "terms": [{"slug": t.slug, "name": t.name, "kind": t.kind} for t in catalog.terms.values()],
        "dashboards": [{"id": d.id, "name": d.name, "tiles": [t.title for t in d.tiles]} for d in boards],
    }
    return provider.complete(
        ctx.db, ctx.user, "instructions",
        "Convert the instruction to changes. Percent values are fractions, so 2% is 0.02. For a lower-is-better "
        "indicator, target is the amber limit and critical the red limit. List any phrase you cannot match in "
        "unclear instead of guessing.",
        context, SCHEMA, check,
    )  # fmt: skip


def _question(ctx: QueryContext, phrase: str, kinds=("indicator", "measure")) -> dict | None:
    options = ambiguous(ctx, phrase, kinds) or closest(ctx, phrase, kinds)
    return {"phrase": phrase, "text": f"Which one do you mean by “{phrase}”?", "options": options[:5]} if options else None


def _by_rules(ctx: QueryContext, text: str, choices: dict, boards: list[Dashboard], reading: Reading) -> None:
    subject: str | None = None
    for clause in split_clauses(text):
        before = len(reading.changes) + len(reading.questions) + len(reading.problems)
        named = [m.slug for m in find_terms(ctx, _without_board(clause, boards), ("indicator",))]
        subject = named[0] if named else subject
        for reader in (_rule_setting, _new_indicator, _new_term, _new_dashboard, _schedule, _remove_tile, _filter, _tile, _limits):
            if reader(ctx, clause, named, subject, choices, boards, reading):
                break
        if len(reading.changes) + len(reading.questions) + len(reading.problems) == before:
            reading.problems.append(f"“{clause}” was not understood. {SUPPORTED}")
    reading.changes = _merge(reading.changes)


def _merge(changes: list[dict]) -> list[dict]:
    """Two statements about the same limits become one change, such as a target and a red limit."""
    merged: list[dict] = []
    for change in changes:
        if change["op"] == "set_target":
            scope = (change["indicator"], change.get("dimension"), change.get("dimension_value"))
            earlier = next((c for c in merged if c["op"] == "set_target" and (c["indicator"], c.get("dimension"), c.get("dimension_value")) == scope), None)
            if earlier:
                earlier.update({k: v for k, v in change.items() if v is not None})
                continue
        merged.append(change)
    return merged


def _board(clause: str, boards: list[Dashboard]) -> Dashboard | None:
    lowered = clause.lower()
    hits = [d for d in boards if d.name.lower() in lowered]
    return max(hits, key=lambda d: len(d.name)) if hits else None


def _without_board(clause: str, boards: list[Dashboard]) -> str:
    board = _board(clause, boards)
    return re.sub(re.escape(board.name), " ", clause, flags=re.I) if board else clause


def _quoted_or_named(clause: str, after: str) -> str | None:
    hit = re.search(rf"\b{after}\b\s+(?:called|named)?\s*[\"“']([^\"”']+)[\"”']", clause, re.I)
    if hit:
        return hit[1].strip()
    hit = re.search(rf"\b{after}\b\s+(?:called|named)\s+(.+?)(?:\s+(?:as|with|from|for|using|showing|that|which)\b|:|$)", clause, re.I)
    return hit[1].strip(" .") if hit else None


# Each reader returns True when the clause belongs to it, also when it only adds a question or problem.


def _rule_setting(ctx, clause, named, subject, choices, boards, reading) -> bool:
    lowered = clause.lower()
    scope = "organisation" if re.search(r"\b(everyone|organi[sz]ation|all users|company)\b", lowered) else "personal"
    if re.search(r"\bcurrency\b|\bin (us )?(dollars|euros|pounds|rupees|pesos)\b", lowered):
        code = next((c for word, c in CURRENCIES.items() if re.search(rf"\b{word}s?\b", lowered)), None)
        if code:
            reading.changes.append({"op": "set_rule", "rule": "currency", "value": code, "scope": scope})
        else:
            reading.problems.append("Say which currency to use, for example US dollars or euros.")
        return True
    hit = re.search(rf"\bfiscal year\b.*?\b({'|'.join(MONTHS)})\b", lowered)
    if hit:
        reading.changes.append({"op": "set_rule", "rule": "fiscal_year_start_month", "value": str(MONTHS.index(hit[1]) + 1), "scope": "organisation"})
        return True
    hit = re.search(r"\b(?:prefer|use|show)\s+(line|area|bar)\s+charts?\s+for\s+trends?\b", lowered)
    if hit:
        reading.changes.append({"op": "set_rule", "rule": "trend_chart", "value": hit[1], "scope": scope})
        return True
    return False


def _new_indicator(ctx, clause, named, subject, choices, boards, reading) -> bool:
    hit = re.search(r"\b(?:create|add|define|make)\s+(?:a\s+|an\s+)?(?:new\s+)?(kpi|kri)\b", clause, re.I)
    if not hit:
        return False
    kind = hit[1].upper()
    name = _quoted_or_named(clause, kind)
    body = re.search(r"\b(?:as|using|from)\b\s+(.+)$", clause, re.I) or re.search(r"[:=]\s*(.+)$", clause)
    if not name or not body:
        reading.problems.append(f"Give the {kind} a name and a formula, for example: create a KPI called Rework rate as rework units divided by units started.")
        return True
    formula_text, phrase = _to_formula(ctx, body[1], choices)
    if phrase:
        question = _question(ctx, phrase, ("measure",))
        if question:
            reading.questions.append(question)
        else:
            reading.problems.append(f"“{phrase}” is not an approved term.")
        return True
    lowered = clause.lower()
    ratio = "/" in formula_text
    reading.changes.append(
        {
            "op": "create_indicator", "kind": kind, "name": name[:1].upper() + name[1:], "formula": formula_text,
            "unit": "percent" if ratio else "number",
            "direction": "higher" if re.search(r"higher is better", lowered) or not re.search(r"lower is better|scrap|defect|waste|cost|downtime|claim|overdue|rework", lowered) else "lower",
        }
    )  # fmt: skip
    return True


def _to_formula(ctx, text: str, choices: dict) -> tuple[str, str | None]:
    """Replaces names with approved terms and words with operators. Returns the first unknown phrase."""
    matches = find_terms(ctx, text, ("measure",))
    out, position = "", 0
    for match in matches:
        out += text[position : match.start] + "{" + match.slug + "}"
        position = match.end
    out += text[position:]
    for phrase, slug in choices.items():
        out = re.sub(re.escape(phrase), "{" + slug + "}", out, flags=re.I)
    for words, symbol in ((r"divided by|over|as a share of|per", "/"), (r"plus|and", "+"), (r"minus|less", "-"), (r"times|multiplied by", "*")):
        out = re.sub(rf"\b(?:{words})\b", symbol, out, flags=re.I)
    out = re.sub(r"\b(the|sum of|total)\b", " ", out, flags=re.I)
    # A sum named after "divided by" is one quantity, so it gets brackets.
    out = re.sub(r"/\s*(\{\w+\}(?:\s*\+\s*\{\w+\})+)", r"/ (\1)", out)
    unknown = re.search(r"[A-Za-z][A-Za-z ]+", re.sub(r"\{\w+\}", "", out))
    return re.sub(r"\s+", " ", out).strip(), unknown[0].strip() if unknown else None


def _new_term(ctx, clause, named, subject, choices, boards, reading) -> bool:
    if not re.search(r"\b(?:define|create|add)\s+(?:a\s+|the\s+)?(?:new\s+)?(?:glossary\s+)?term\b", clause, re.I):
        return False
    hit = re.search(r"\bterm\b\s+(?:called\s+|named\s+)?[\"“']?(.+?)[\"”']?\s+(?:as|to mean|meaning)\s+(.+)$", clause, re.I)
    if not hit:
        reading.problems.append("Give the term a definition, for example: define the term Rework units as units repaired before shipping.")
        return True
    reading.changes.append({"op": "draft_term", "name": hit[1].strip(), "definition": hit[2].strip().capitalize(), "domain": "General"})
    return True


def _new_dashboard(ctx, clause, named, subject, choices, boards, reading) -> bool:
    if not re.search(r"\b(?:create|make)\s+(?:a\s+|an\s+)?(?:new\s+)?(?:dashboard|report)\b", clause, re.I):
        return False
    if not named:
        reading.problems.append("Name at least one KPI or KRI for the new dashboard.")
        return True
    name = _quoted_or_named(clause, "(?:dashboard|report)") or " and ".join(ctx.catalog.label(s) for s in named[:2])
    reading.changes.append({"op": "create_dashboard", "name": name, "indicators": list(dict.fromkeys(named))[:12]})
    return True


def _schedule(ctx, clause, named, subject, choices, boards, reading) -> bool:
    lowered = clause.lower()
    if not re.search(r"\b(send|schedule|email)\b", lowered):
        return False
    board = _board(clause, boards)
    if not board:
        reading.problems.append("Name the dashboard to send, exactly as it appears in the library.")
        return True
    day = next((i for i, d in enumerate(WEEKDAYS) if d in lowered), None)
    frequency = "weekly" if day is not None or "week" in lowered else "monthly" if "month" in lowered else "daily"
    hit = re.search(r"\bat\s+(\d{1,2})(?::(\d\d))?\s*(am|pm)?", lowered)
    hour = int(hit[1]) % 24 if hit else 7
    if hit and hit[3]:
        hour = hour % 12 + (12 if hit[3] == "pm" else 0)
    form = next((f for word, f in (("powerpoint", "pptx"), ("ppt", "pptx"), ("excel", "xlsx")) if word in lowered), "pdf")
    reading.changes.append(
        {"op": "create_schedule", "dashboard": board.id, "frequency": frequency, "weekday": day or 0,
         "at_time": f"{hour:02d}:{int(hit[2]) if hit and hit[2] else 0:02d}", "format": form}
    )  # fmt: skip
    return True


def _remove_tile(ctx, clause, named, subject, choices, boards, reading) -> bool:
    if not re.search(r"\b(remove|delete)\b", clause, re.I):
        return False
    board = _board(clause, boards)
    rest = _without_board(clause, boards).lower()
    if not board:
        reading.problems.append("Name the dashboard to change, exactly as it appears in the library.")
        return True
    hits = [t for t in board.tiles if t.title.lower() in rest]
    hits = hits or [t for t in board.tiles if any(m.get("indicator") in named for m in (t.plan or {}).get("measures", []))]
    if not hits:
        reading.problems.append(f"No tile on {board.name} matches this request.")
    reading.changes += [{"op": "remove_tile", "dashboard": board.id, "tile": t.id} for t in hits]
    return True


def _filter(ctx, clause, named, subject, choices, boards, reading) -> bool:
    if not re.search(r"\bfilters?\b", clause, re.I):
        return False
    board = _board(clause, boards)
    dims = [m.slug for m in find_terms(ctx, _without_board(clause, boards), ("dimension",))]
    if not board:
        reading.problems.append("Name the dashboard to change, exactly as it appears in the library.")
    elif not dims:
        reading.problems.append("Name an approved breakdown to filter by, such as region or plant.")
    else:
        reading.changes += [{"op": "add_filter", "dashboard": board.id, "term": d} for d in dims]
    return True


def _tile(ctx, clause, named, subject, choices, boards, reading) -> bool:
    if not re.search(r"\b(add|include|put)\b", clause, re.I):
        return False
    board = _board(clause, boards)
    if not board:
        reading.problems.append("Name the dashboard to change, exactly as it appears in the library.")
        return True
    rest = _without_board(clause, boards)
    chosen = named or ([subject] if subject and re.search(r"\b(it|this|that)\b", rest, re.I) else [])
    if not chosen:
        phrase = re.sub(r"\b(add|include|put|the|to|on|a|an|as|chart|dashboard|tile|card|line|bar)\b", " ", rest, flags=re.I)
        phrase = re.sub(r"\s+", " ", phrase).strip()
        if phrase in choices:
            chosen = [choices[phrase]]
        else:
            question = _question(ctx, phrase, ("indicator",)) if phrase else None
            if question:
                reading.questions.append(question)
            else:
                reading.problems.append("Name an approved KPI or KRI to add.")
            return True
    chart = next((c for word, c in CHART_WORDS.items() if re.search(rf"\b{word}\b", rest, re.I)), "line")
    reading.changes += [{"op": "add_tile", "dashboard": board.id, "indicator": s, "chart": chart} for s in chosen]
    return True


def _limits(ctx, clause, named, subject, choices, boards, reading) -> bool:
    lowered = clause.lower()
    red = re.search(r"\b(red|critical)\b", lowered)
    amber = re.search(r"\b(amber|yellow|watch|early[- ]warning|warning)\b", lowered)
    if not (red or amber or re.search(r"\b(target|limit|threshold|goal)\b", lowered)):
        return False
    slug = named[0] if named else None
    if not slug:
        phrase = re.sub(rf"\b({VERBS}|the|its|target|limit|threshold|goal|to|at|above|below|over|under|for|all|it|red|amber|critical|when|if|is|goes|from)\b|{NUMBER}", " ", lowered)
        phrase = re.sub(r"\s+", " ", phrase).strip(" ,.%")
        options = ambiguous(ctx, phrase, ("indicator",)) if phrase else []
        if phrase in choices:
            slug = choices[phrase]
        elif len(options) == 1:
            slug = options[0]["slug"]
        elif len(options) > 1 or (phrase and not subject):
            question = _question(ctx, phrase, ("indicator",))
            if question:
                reading.questions.append(question)
            else:
                reading.problems.append(f"“{phrase}” is not an approved KPI or KRI.")
            return True
        else:
            slug = subject
    if not slug:
        reading.problems.append("Name the KPI or KRI to change.")
        return True
    indicator = ctx.catalog.indicators[slug]
    scope = _scope(ctx, clause)
    text = re.sub(r"\bfrom\s+(\d{1,2}\s+)?[a-z]+(\s+20\d\d)?\b", " ", lowered)
    if scope.get("dimension_value"):
        text = text.replace(scope["dimension_value"].lower(), " ")
    value = read_number(text, indicator.unit)
    if value is None:
        reading.problems.append(f"Give a number for {indicator.name}.")
        return True
    change = {"op": "set_target", "indicator": slug, **scope, "critical" if red else "target": value}
    start = start_from(clause, ctx.today)
    if start:
        change["valid_from"] = start
    reading.changes.append(change)
    return True


def _scope(ctx: QueryContext, clause: str) -> dict:
    """"for Plant B" limits a target to one value. "for all plants" does not."""
    from .matching import find_values

    if re.search(r"\bfor\s+(all|every|each)\b", clause, re.I):
        return {}
    dims = [t.slug for t in ctx.catalog.terms.values() if t.kind == "dimension"]
    for found in find_values(ctx, clause, dims):
        return {"dimension": found["term"], "dimension_value": found["value"][0]}
    return {}


def valid_chart(name: str | None) -> str:
    return name if name in CHARTS and name != "text" else "line"


__all__ = ["GRAINS", "SUPPORTED", "interpret", "split_clauses", "valid_chart"]
