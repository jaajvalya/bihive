"""Finds approved terms, indicators, values and periods in plain text."""

import re
from dataclasses import dataclass
from datetime import date, timedelta

from ..engine.execute import QueryContext, filter_choices
from ..engine.plan import GRAINS, month_shift, period_start
from ..errors import AppError
from .embeddings import built_in, similarity

MONTHS = ["january", "february", "march", "april", "may", "june", "july", "august", "september", "october", "november", "december"]
NUMBER = r"(\d[\d,]*(?:\.\d+)?)\s*(%|percent|hours?|h\b|days?|k\b|m\b|million|thousand)?"


@dataclass
class Match:
    slug: str
    label: str
    kind: str  # indicator, measure, dimension
    start: int
    end: int


def _names(ctx: QueryContext, kinds: set[str]):
    catalog = ctx.catalog
    if "indicator" in kinds:
        for item in catalog.indicators.values():
            yield item.name, item.slug, item.name, "indicator"
            initials = "".join(w[0] for w in re.findall(r"[A-Za-z]+", item.name) if w.lower() not in ("of", "the", "in"))
            if len(initials) >= 3:
                yield initials, item.slug, item.name, "indicator"
    for term in catalog.terms.values():
        if term.kind in kinds:
            for name in [term.name, *(term.synonyms or [])]:
                yield name, term.slug, term.name, term.kind


def _pattern(name: str) -> str:
    words = [re.escape(w) for w in re.findall(r"[a-z0-9]+", name.lower())]
    return r"(?<![a-z0-9])" + r"[\s\-_/]+".join(words) + r"(?:e?s)?(?![a-z0-9])" if words else r"(?!)"


def find_terms(ctx: QueryContext, text: str, kinds=("indicator", "measure", "dimension")) -> list[Match]:
    """Names in the text, longest first, without overlaps. An indicator wins over a term with the same name."""
    lowered, found = text.lower(), []
    rank = {"indicator": 0, "measure": 1, "dimension": 2}
    for name, slug, label, kind in _names(ctx, set(kinds)):
        for hit in re.finditer(_pattern(name), lowered):
            found.append(Match(slug, label, kind, hit.start(), hit.end()))
    found.sort(key=lambda m: (m.start - m.end, rank[m.kind]))
    chosen: list[Match] = []
    for match in found:
        if all(match.end <= c.start or match.start >= c.end for c in chosen):
            chosen.append(match)
    return sorted(chosen, key=lambda m: m.start)


def closest(ctx: QueryContext, phrase: str, kinds=("indicator", "measure"), count: int = 4) -> list[dict]:
    """Nearest approved names for an unclear phrase, offered as choices."""
    vector, scored = built_in(phrase), {}
    for name, slug, label, kind in _names(ctx, set(kinds)):
        score = similarity(vector, built_in(name))
        if score > scored.get(slug, (0, None))[0]:
            scored[slug] = (score, {"slug": slug, "label": label, "kind": kind})
    ranked = sorted(scored.values(), key=lambda s: -s[0])
    return [item for score, item in ranked[:count] if score > 0.15]


def ambiguous(ctx: QueryContext, phrase: str, kinds=("indicator", "measure")) -> list[dict]:
    """All items whose name or synonym equals or contains the phrase, for example "downtime"."""
    pattern, found = _pattern(phrase), {}
    for name, slug, label, kind in _names(ctx, set(kinds)):
        if re.search(pattern, name.lower()):
            found[slug] = {"slug": slug, "label": label, "kind": kind}
    return list(found.values())


def find_values(ctx: QueryContext, text: str, dimensions: list[str]) -> list[dict]:
    """Filters for dimension values named in the text, such as "Plant B"."""
    lowered, filters = text.lower(), []
    for slug in dimensions:
        try:
            choices = filter_choices(ctx, slug)
        except AppError:
            continue
        hits = [v for v in choices if isinstance(v, str) and re.search(_exact(v), lowered)]
        if hits:
            filters.append({"term": slug, "op": "in", "value": hits})
    return filters


def _exact(value: str) -> str:
    return r"(?<![a-z0-9])" + re.escape(value.lower()) + r"(?![a-z0-9])"


def find_period(text: str, today: date, fiscal_start: int = 1) -> dict | None:
    lowered = text.lower()
    hit = re.search(r"(?:last|past|previous|recent)\s+(\d+)\s+(day|week|month|quarter|year)s?", lowered)
    if hit:
        return {"last": min(int(hit[1]), 1000), "unit": hit[2]}
    if re.search(r"\b(this year|year to date|ytd)\b", lowered):
        return {"start": period_start(today, "year", fiscal_start).isoformat(), "end": today.isoformat()}
    hit = re.search(r"\b(?:last|previous)\s+(week|month|quarter|year)\b", lowered)
    if hit:
        end = period_start(today, hit[1], fiscal_start) - timedelta(days=1)
        return {"start": period_start(end, hit[1], fiscal_start).isoformat(), "end": end.isoformat()}
    hit = re.search(r"\bthis\s+(week|month|quarter)\b", lowered)
    if hit:
        return {"last": 1, "unit": hit[1]}
    hit = re.search(r"\bq([1-4])\s+(20\d\d)\b", lowered)
    if hit:
        first = month_shift(date(int(hit[2]), 1, 1), (int(hit[1]) - 1) * 3)
        return {"start": first.isoformat(), "end": (month_shift(first, 3) - timedelta(days=1)).isoformat()}
    hit = re.search(rf"\b({'|'.join(MONTHS)})\s+(20\d\d)\b", lowered)
    if hit:
        first = date(int(hit[2]), MONTHS.index(hit[1]) + 1, 1)
        return {"start": first.isoformat(), "end": (month_shift(first, 1) - timedelta(days=1)).isoformat()}
    hit = re.search(r"\b(?:in|for|during)\s+(20\d\d)\b", lowered)
    if hit:
        return {"start": f"{hit[1]}-01-01", "end": f"{hit[1]}-12-31"}
    return None


def find_grain(text: str) -> str | None:
    lowered = text.lower()
    for word, grain in (("daily", "day"), ("weekly", "week"), ("monthly", "month"), ("quarterly", "quarter"), ("yearly", "year"), ("annual", "year")):
        if re.search(rf"\b{word}\b", lowered):
            return grain
    hit = re.search(rf"\b(?:by|per|each|every)\s+({'|'.join(GRAINS)})\b", lowered)
    if hit:
        return hit[1]
    return "month" if re.search(r"\b(trend|over time)\b", lowered) else None


def start_from(text: str, today: date) -> str | None:
    """"from January" means the next January, unless a year is given."""
    hit = re.search(rf"\bfrom\s+(?:(\d{{1,2}})\s+)?({'|'.join(MONTHS)})(?:\s+(20\d\d))?", text.lower())
    if hit:
        month = MONTHS.index(hit[2]) + 1
        year = int(hit[3]) if hit[3] else today.year + (1 if month <= today.month else 0)
        try:
            return date(year, month, int(hit[1] or 1)).isoformat()
        except ValueError:
            return None
    hit = re.search(r"\bfrom\s+(20\d\d-\d\d-\d\d)", text)
    return hit[1] if hit else None


def read_number(text: str, unit: str) -> float | None:
    """Reads the first number. Percent indicators are stored as fractions, so 2% becomes 0.02."""
    hit = re.search(NUMBER, text.lower())
    if not hit:
        return None
    value = float(hit[1].replace(",", ""))
    suffix = hit[2] or ""
    if suffix in ("%", "percent"):
        return round(value / 100, 8)
    if suffix in ("k", "thousand"):
        return value * 1e3
    if suffix in ("m", "million"):
        return value * 1e6
    return round(value / 100, 8) if unit == "percent" and value > 1 else value
