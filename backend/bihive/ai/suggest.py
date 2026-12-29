"""Drafts glossary terms for fields. Drafts carry a confidence level and are unused until approved."""

import time

from sqlalchemy import select

from ..engine.execute import QueryContext
from ..engine.policy import MASKED_SENSITIVITIES
from ..models import Dataset, Field, GlossaryTerm, Indicator, UserAccount
from ..services.definitions import save_term, slugify
from . import provider

SCHEMA = {
    "type": "object", "additionalProperties": False, "required": ["terms"],
    "properties": {"terms": {"type": "array", "items": {
        "type": "object", "additionalProperties": False,
        "required": ["field", "name", "definition", "kind", "aggregation", "synonyms", "confidence"],
        "properties": {
            "field": {"type": "string"}, "name": {"type": "string", "maxLength": 100},
            "definition": {"type": "string", "maxLength": 500}, "kind": {"enum": ["measure", "dimension"]},
            "aggregation": {"enum": ["sum", "avg", "min", "max", "count", "count_distinct", "avg_over_time", "none"]},
            "synonyms": {"type": "array", "maxItems": 5, "items": {"type": "string"}},
            "confidence": {"type": "number", "minimum": 0, "maximum": 1},
        },
    }}},
}  # fmt: skip


def _rule_draft(item: Field, dataset: Dataset) -> dict:
    """Confidence reflects how much the name, type and statistics say. A source comment helps most."""
    numeric = item.data_type in ("integer", "number")
    lowered = item.path.lower()
    aggregation = "none"
    if numeric:
        aggregation = "avg" if any(w in lowered for w in ("rate", "ratio", "pct", "percent", "score")) else "sum"
    confidence = 0.45 + (0.25 if item.description else 0) + (0.1 if item.profile else 0)
    if not numeric and (item.profile or {}).get("distinct", 999) <= 50:
        confidence += 0.1
    unit = f", in {item.unit}" if item.unit else ""
    what = item.description or f"{item.label}{unit}, recorded in {dataset.label.lower()}"
    return {
        "field": item.path, "name": item.label, "definition": what.rstrip(".") + ".",
        "kind": "measure" if numeric else "dimension", "aggregation": aggregation, "synonyms": [],
        "confidence": round(min(confidence, 0.9), 2),
    }  # fmt: skip


def suggest_terms(ctx: QueryContext, dataset: Dataset, field_ids: list[str], domain: str, owner: UserAccount) -> list[GlossaryTerm]:
    provider.ensure_allowed(ctx.db, ctx.user, "definitions")
    started, db = time.perf_counter(), ctx.db
    fields = [f for f in dataset.fields if not f.removed and (not field_ids or f.id in field_ids)]
    # Personal fields are drafted only when a steward picks them by hand.
    fields = [f for f in fields if f.data_type not in ("date", "datetime") and (field_ids or f.sensitivity not in MASKED_SENSITIVITIES)]
    mapped = {m.field_id for t in db.scalars(select(GlossaryTerm).where(GlossaryTerm.state != "retired")) for m in t.mappings}
    fields = [f for f in fields if f.id not in mapped][:40]
    if not fields:
        return []
    # Names and statistics only. Ranges of sensitive fields were never stored, and values are not sent.
    context = {
        "dataset": {"name": dataset.label, "description": dataset.description},
        "fields": [
            {"field": f.path, "label": f.label, "type": f.data_type, "comment": f.description, "unit": f.unit,
             "distinct": (f.profile or {}).get("distinct")}
            for f in fields if f.sensitivity != "restricted"
        ],
    }  # fmt: skip
    names = {f.path for f in fields}

    def check(data):
        if {t["field"] for t in data["terms"]} - names:
            raise ValueError("A term names a field that is not in the context")

    answer = provider.complete(
        db, ctx.user, "definitions", "Draft one business term for each field, in plain business words.", context, SCHEMA, check
    )
    if answer:
        drafts = answer[0]["terms"]
    else:
        drafts = [_rule_draft(f, dataset) for f in fields]
        provider.record(db, ctx.user, "definitions", provider.BUILT_IN, "success", started)
    by_path = {f.path: f for f in fields}
    taken = set(db.scalars(select(GlossaryTerm.slug))) | set(db.scalars(select(Indicator.slug)))
    created = []
    for draft in drafts:
        field, name = by_path[draft["field"]], draft["name"]
        if slugify(name) in taken:
            name = f"{name} ({dataset.label})"
        if slugify(name) in taken:
            continue
        taken.add(slugify(name))
        values = {
            "name": name, "kind": draft["kind"], "definition": draft["definition"], "domain": domain, "owner_id": owner.id,
            "synonyms": draft["synonyms"], "unit": field.unit or "number",
            "aggregation": None if draft["aggregation"] == "none" else draft["aggregation"],
        }  # fmt: skip
        if values["kind"] == "measure" and not values["aggregation"]:
            values["aggregation"] = "sum"
        mapping = [{"field_id": field.id, "preferred": True}]
        created.append(save_term(db, values, mapping, source="ai", confidence=draft["confidence"]))
    return created
