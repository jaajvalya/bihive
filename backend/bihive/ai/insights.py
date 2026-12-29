"""Written insights. The platform computes facts from query results and the text may only repeat them."""

import hashlib
import json
import re
import time

from ..engine.cache import cache
from ..engine.execute import QueryContext
from ..format import format_date, format_value
from . import provider

MIN_GROUP = 5
SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["sentences"],
    "properties": {"sentences": {"type": "array", "maxItems": 5, "items": {"type": "string"}}},
}
_NUMBER = re.compile(r"\d[\d,]*(?:\.\d+)?")


def _numbers(text: str) -> set[float]:
    return {float(n.replace(",", "").rstrip(".")) for n in _NUMBER.findall(text)}


def numbers_match(text: str, facts: list[dict]) -> bool:
    """Every number in the text must appear in a fact, written with the same precision."""
    allowed = set().union(*(_numbers(f["text"]) for f in facts)) if facts else set()
    return _numbers(text) <= allowed


def _change(new: float, old: float, column: dict, currency: str) -> tuple[str, float] | None:
    if old in (None, 0) or new is None:
        return None
    if column.get("unit") == "percent":
        points = (new - old) * 100
        return f"{abs(points):.{2 if abs(points) < 0.1 else 1}f} points", abs(points) / 2
    share = (new - old) / abs(old)
    return f"{abs(share):.1%}", abs(share)


def facts_for(result: dict, currency: str = "USD", today: str = "") -> list[dict]:
    """Notable, already computed statements about one result. Groups smaller than five rows are left out."""
    columns, rows = result["columns"], result["rows"]
    sizes = result["meta"].get("group_sizes") or []
    if len(sizes) == len(rows):
        rows = [r for r, n in zip(rows, sizes, strict=True) if n >= MIN_GROUP or n == 0 or len(rows) == 1]
    measures = [c for c in columns if c["role"] == "measure"]
    times = [c for c in columns if c["role"] == "time"]
    groups = [c for c in columns if c["role"] == "dimension"]
    facts = []
    for measure in measures[:2]:
        key, name, unit = measure["key"], measure["label"], measure.get("unit", "")
        lower = measure.get("direction") == "lower"

        def show(value, unit=unit):
            return format_value(value, unit, currency)

        if times and not groups:
            time_key, grain = times[0]["key"], times[0]["grain"]
            points = [r for r in rows if r[key] is not None and r[time_key]]
            # The current period is still filling up, so it is not compared.
            if points and today and points[-1][time_key][:7] == today[:7] and grain == "month":
                points = points[:-1]
            if len(points) < 2:
                continue
            first, before, last = points[0], points[-2], points[-1]
            for old, phrase in ((first, "since"), (before, "from")):
                change = _change(last[key], old[key], measure, currency)
                if change and change[1] >= 0.03:
                    way = "rose" if last[key] > old[key] else "fell"
                    good = (last[key] < old[key]) == lower
                    facts.append(
                        {
                            "text": f"{name} {way} by {change[0]} {phrase} {format_date(old[time_key], grain)}, "
                            f"from {show(old[key])} to {show(last[key])} in {format_date(last[time_key], grain)}.",
                            "weight": change[1] * (1.0 if phrase == "since" else 0.8),
                            "tone": "good" if good else "bad",
                        }
                    )
        elif len(groups) == 1 and not times:
            group = groups[0]
            points = sorted((r for r in rows if r[key] is not None and r[group["key"]] is not None), key=lambda r: -r[key])
            if len(points) < 2:
                continue
            top, bottom = points[0], points[-1]
            if measure.get("unit") != "percent" and "additive" in measure and measure["additive"]:
                total = sum(p[key] for p in points)
                share = top[key] / total if total else 0
                if share > 1.3 / len(points):
                    facts.append(
                        {
                            "text": f"{top[group['key']]} accounts for {show(top[key])} of {show(total)} "
                            f"{name.lower()} ({share:.0%}).",
                            "weight": share,
                            "tone": "bad" if lower else "good",
                        }
                    )
                continue
            change = _change(top[key], bottom[key], measure, currency)
            if change and change[1] >= 0.05:
                worst, best = (top, bottom) if lower else (bottom, top)
                facts.append(
                    {
                        "text": f"{name} is weakest at {worst[group['key']]} ({show(worst[key])}) and strongest at "
                        f"{best[group['key']]} ({show(best[key])}).",
                        "weight": change[1] * 0.9,
                        "tone": "bad",
                    }
                )
    return facts


def card_fact(result: dict, currency: str = "USD") -> list[dict]:
    card, column = result.get("card") or {}, next((c for c in result["columns"] if c["role"] == "measure"), None)
    if not column or card.get("target") is None or card.get("value") is None or card["status"] in ("none", "on_target"):
        return []
    value, target = (format_value(v, column["unit"], currency) for v in (card["value"], card["target"]))
    word = "critical" if card["status"] == "critical" else "on watch"
    text = f"{column['label']} is {word} at {value} against a target of {target}."
    return [{"text": text, "weight": 1.2 if word == "critical" else 0.7, "tone": "bad"}]


def write(ctx: QueryContext, results: list[dict], currency: str = "USD") -> dict:
    """Returns sentences that passed the number check, with the facts they rest on."""
    provider.ensure_allowed(ctx.db, ctx.user, "insights")
    today, facts = ctx.today.isoformat(), []
    for result in results:
        facts += card_fact(result, currency) if "card" in result else facts_for(result, currency, today)
    unique = {f["text"]: f for f in facts}
    facts = sorted(unique.values(), key=lambda f: -f["weight"])[:6]
    if not facts:
        return {"sentences": ["No notable changes were found in these numbers."], "facts": [], "engine": provider.BUILT_IN}

    def check(data):
        if not numbers_match(" ".join(data["sentences"]), facts):
            raise ValueError("A number does not match the facts. Repeat figures exactly as written")

    # The same facts give the same text, so reopening a page costs nothing.
    key = "insight:" + hashlib.sha256(json.dumps([currency, *(f["text"] for f in facts)]).encode()).hexdigest()
    saved = cache().get(key)
    if saved:
        return saved
    answer = provider.complete(
        ctx.db, ctx.user, "insights",
        "Write up to four short sentences for a business reader, most important first. Use figures exactly as "
        "written in the facts and add no others.",
        {"facts": [f["text"] for f in facts]}, SCHEMA, check, small=True,
    )  # fmt: skip
    if answer:
        written = {"sentences": answer[0]["sentences"], "facts": [f["text"] for f in facts], "engine": answer[1]}
        cache().put(key, written, 6 * 3600)
        return written
    provider.record(ctx.db, ctx.user, "insights", provider.BUILT_IN, "success", time.perf_counter())
    sentences = [f["text"] for f in facts[:4]]
    return {"sentences": sentences, "facts": sentences, "engine": provider.BUILT_IN}
