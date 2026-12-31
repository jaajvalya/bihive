"""Glossary terms, KPIs and KRIs: versions, approval, targets, import, export and where-used.

States: draft, in_review, approved, retired. An approved row is never edited. A change creates the
next version, and approving it retires the one before.
"""

import csv
import io
import json
import re

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from ..ai.embeddings import embed
from ..audit import audit
from ..db import new_id, utcnow
from ..engine import formula
from ..engine.plan import AGGREGATIONS, GRAINS
from ..errors import Conflict, Forbidden, Invalid, NotFound
from ..models import (
    Approval,
    Dashboard,
    DashboardVersion,
    Dataset,
    Field,
    GlossaryTerm,
    Indicator,
    IndicatorTarget,
    ReportRequest,
    TermMapping,
    UserAccount,
)
from ..security.rbac import STEWARD
from .notify import notify, users_with_role

TERM_FIELDS = (
    "name", "kind", "definition", "domain", "owner_id", "synonyms", "examples", "aggregation", "unit", "parent_slug",
)  # fmt: skip
INDICATOR_FIELDS = (
    "kind", "name", "description", "domain", "formula", "unit", "direction", "grain", "breakdowns", "owner_id",
    "risk_category", "risk_appetite", "escalation_contact_id", "linked_kpis",
)  # fmt: skip
UNITS = ("percent", "number", "currency", "hours", "days", "ratio")
MODELS = {"term": GlossaryTerm, "indicator": Indicator}


def slugify(name: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "_", name.lower()).strip("_")
    if not slug or slug in GRAINS:
        raise Invalid("Choose a different name", field="name")
    return slug[:200]


# --- Validation -------------------------------------------------------------


def validate_term(db: Session, values: dict) -> None:
    for name, label in (("name", "Name"), ("definition", "Definition"), ("domain", "Domain"), ("owner_id", "Owner")):
        if not str(values.get(name) or "").strip():
            raise Invalid(f"{label} is required", field=name)
    if values.get("kind") not in ("measure", "dimension"):
        raise Invalid("Choose measure or breakdown", field="kind")
    if values["kind"] == "measure" and values.get("aggregation") not in AGGREGATIONS:
        raise Invalid("Choose how the measure is added up", field="aggregation")
    if not db.get(UserAccount, values["owner_id"]):
        raise Invalid("Choose an owner from the list", field="owner_id")


def duplicates(db: Session, name: str, synonyms: list[str], domain: str, key: str | None = None) -> list[str]:
    """Names of current terms in the same domain that share the name or a synonym."""
    wanted = {name.strip().lower(), *(s.strip().lower() for s in synonyms)} - {""}
    found = []
    for term in db.scalars(select(GlossaryTerm).where(GlossaryTerm.domain == domain, GlossaryTerm.state != "retired")):
        used = {term.name.lower(), *(s.lower() for s in term.synonyms or [])}
        if term.key != key and used & wanted:
            found.append(term.name)
    return sorted(set(found))


def approved_slugs(db: Session, kind: str | None = None) -> set[str]:
    query = select(GlossaryTerm.slug).where(GlossaryTerm.state == "approved")
    return set(db.scalars(query.where(GlossaryTerm.kind == kind) if kind else query))


def validate_indicator(db: Session, values: dict, targets: list[dict]) -> None:
    required = (("name", "Name"), ("unit", "Unit"), ("direction", "Good direction"), ("owner_id", "Owner"))
    for name, label in required:
        if not str(values.get(name) or "").strip():
            raise Invalid(f"{label} is required", field=name)
    if values["unit"] not in UNITS:
        raise Invalid("Choose a unit from the list", field="unit")
    if values["direction"] not in ("higher", "lower"):
        raise Invalid("Choose whether higher or lower is better", field="direction")
    if values.get("grain", "month") not in GRAINS:
        raise Invalid("Choose a time grain from the list", field="grain")
    if not db.get(UserAccount, values["owner_id"]):
        raise Invalid("Choose an owner from the list", field="owner_id")
    tree = formula.parse(values.get("formula") or "")
    approved = {t.slug: t for t in db.scalars(select(GlossaryTerm).where(GlossaryTerm.state == "approved"))}
    for slug in formula.terms(tree):
        if slug not in approved:
            raise Invalid(f"“{slug.replace('_', ' ')}” is not an approved term", field="formula")
        if approved[slug].kind != "measure":
            raise Invalid(f"{approved[slug].name} is a breakdown and cannot be used in a formula", field="formula")
        if not approved[slug].mappings:
            raise Invalid(f"{approved[slug].name} is not mapped to a field yet", field="formula")
    for slug in values.get("breakdowns") or []:
        if slug not in approved or approved[slug].kind != "dimension":
            raise Invalid(f"“{slug.replace('_', ' ')}” is not an approved breakdown", field="breakdowns")
    if values["kind"] == "KRI":
        if not values.get("risk_category"):
            raise Invalid("A KRI needs a risk category", field="risk_category")
        if not values.get("escalation_contact_id"):
            raise Invalid("A KRI needs an escalation contact", field="escalation_contact_id")
        if not targets:
            raise Invalid("A KRI needs an early-warning level and a critical level", field="targets")
    elif values["kind"] != "KPI":
        raise Invalid("Choose KPI or KRI", field="kind")
    validate_targets(targets, values["direction"])


def validate_targets(targets: list[dict], direction: str) -> None:
    seen: list[dict] = []
    for item in targets:
        target, critical = item.get("target"), item.get("critical")
        if not all(isinstance(v, int | float) and not isinstance(v, bool) for v in (target, critical)):
            raise Invalid("Give both limits as numbers", field="targets")
        if direction == "lower" and critical < target:
            raise Invalid("When lower is better, the critical limit must be at or above the target", field="targets")
        if direction == "higher" and critical > target:
            raise Invalid("When higher is better, the critical limit must be at or below the target", field="targets")
        if bool(item.get("dimension")) != bool(item.get("dimension_value")):
            raise Invalid("Choose both the breakdown and its value", field="targets")
        start, end = item.get("valid_from") or "0001-01-01", item.get("valid_to") or "9999-12-31"
        if start > end:
            raise Invalid("A target period starts after it ends", field="targets")
        for other in seen:
            same_scope = (other.get("dimension"), other.get("dimension_value")) == (
                item.get("dimension"), item.get("dimension_value"),
            )  # fmt: skip
            bounded = bool(item.get("valid_from") or item.get("valid_to")) == bool(
                other.get("valid_from") or other.get("valid_to")
            )
            overlap = start <= (other.get("valid_to") or "9999-12-31") and (other.get("valid_from") or "0001-01-01") <= end
            if same_scope and bounded and overlap:
                raise Invalid("Two targets cover the same period and scope", field="targets")
        seen.append(item)


# --- Versions ---------------------------------------------------------------


def current(db: Session, kind: str, key: str):
    """The approved version, or the newest one when nothing is approved yet."""
    model = MODELS[kind]
    rows = list(db.scalars(select(model).where(model.key == key).order_by(model.version.desc())))
    if not rows:
        raise NotFound()
    return next((r for r in rows if r.state == "approved"), rows[0])


def _check_slug(db: Session, model, slug: str, key: str | None) -> None:
    clash = db.scalar(select(model).where(model.slug == slug, model.key != (key or "")))
    if clash:
        raise Conflict(f"“{clash.name}” already uses this name. Choose a different name.", field="name")
    other = Indicator if model is GlossaryTerm else GlossaryTerm
    clash = db.scalar(select(other).where(other.slug == slug))
    if clash:
        raise Conflict(f"“{clash.name}” already uses this name. Choose a different name.", field="name")


def _set_mappings(db: Session, term: GlossaryTerm, mappings: list[dict]) -> None:
    ids = [m["field_id"] for m in mappings]
    if len(ids) != len(set(ids)):
        raise Invalid("The same field is mapped twice", field="mappings")
    known = set(
        db.scalars(select(Field.id).join(Dataset).where(Field.id.in_(ids), Dataset.selected.is_(True)))
    )  # fmt: skip
    if set(ids) - known:
        raise Invalid("A mapped field is not available", field="mappings")
    preferred = [m for m in mappings if m.get("preferred")]
    if mappings and len(preferred) != 1:
        raise Invalid("Mark exactly one field as preferred", field="mappings")
    term.mappings[:] = []
    db.flush()
    term.mappings.extend(TermMapping(field_id=m["field_id"], preferred=bool(m.get("preferred"))) for m in mappings)


def save_term(db: Session, values: dict, mappings: list[dict] | None, key: str | None = None, **extra) -> GlossaryTerm:
    validate_term(db, values)
    values = {k: values.get(k) for k in TERM_FIELDS if k in values}
    values["synonyms"] = [s.strip() for s in values.get("synonyms") or [] if s.strip()]
    if values["kind"] == "dimension":
        values["aggregation"] = None
    if key is None:
        slug = slugify(values["name"])
        _check_slug(db, GlossaryTerm, slug, None)
        term = GlossaryTerm(key=new_id(), slug=slug, **values, **extra)
        db.add(term)
        old = None
    else:
        term, old = _draft_of(db, GlossaryTerm, key)
        for name, value in values.items():
            setattr(term, name, value)
    if mappings is None and old is not None:
        mappings = [{"field_id": m.field_id, "preferred": m.preferred} for m in old.mappings]
    if mappings is not None:
        db.flush()
        _set_mappings(db, term, mappings)
    term.edited_by = db.info.get("user_id")
    term.embedding = embed(" ".join([term.name, *term.synonyms, term.definition]))
    db.flush()
    return term


def save_indicator(db: Session, values: dict, targets: list[dict], key: str | None = None) -> Indicator:
    validate_indicator(db, values, targets)
    values = {k: values[k] for k in INDICATOR_FIELDS if k in values}
    if key is None:
        slug = slugify(values["name"])
        _check_slug(db, Indicator, slug, None)
        item = Indicator(key=new_id(), slug=slug, **values)
        db.add(item)
    else:
        item, _ = _draft_of(db, Indicator, key)
        for name, value in values.items():
            setattr(item, name, value)
        item.targets[:] = []
        db.flush()
    item.edited_by = db.info.get("user_id")
    optional = ("dimension", "dimension_value", "valid_from", "valid_to")
    item.targets.extend(
        IndicatorTarget(target=t["target"], critical=t["critical"], **{n: t.get(n) or None for n in optional})
        for t in targets
    )
    db.flush()
    return item


def _draft_of(db: Session, model, key: str):
    """The open draft for a key, or a new version copied from the newest one."""
    rows = list(db.scalars(select(model).where(model.key == key).order_by(model.version.desc())))
    if not rows:
        raise NotFound()
    newest = rows[0]
    if newest.state == "draft":
        return newest, newest
    if newest.state == "in_review":
        raise Conflict("This item is waiting for approval. Withdraw it before making changes.")
    base = next((r for r in rows if r.state == "approved"), newest)
    names = TERM_FIELDS if model is GlossaryTerm else INDICATOR_FIELDS
    draft = model(key=key, version=newest.version + 1, slug=base.slug, **{n: getattr(base, n) for n in names})
    db.add(draft)
    return draft, base


def submit(db: Session, kind: str, item, user: UserAccount) -> Approval:
    if item.state != "draft":
        raise Conflict("Only a draft can be sent for approval")
    if kind == "term" and not item.owner_id:
        raise Invalid("Choose an owner before sending for approval", field="owner_id")
    item.state = "in_review"
    title = f"{item.name}, version {item.version}"
    approval = Approval(object_type=kind, object_id=item.id, title=title, requested_by=user.id)
    db.add(approval)
    db.flush()
    stewards = [u for u in users_with_role(db, STEWARD) if u != user.id]
    notify(db, stewards, "approval", f"Approval needed: {title}", f"Requested by {user.display_name}", "/glossary?tab=approvals")
    audit(db, f"{kind}.submit", user=user, object_type=kind, object_id=item.id, object_name=title)
    return approval


def withdraw(db: Session, kind: str, item, user: UserAccount) -> None:
    if item.state != "in_review":
        raise Conflict("Only an item in review can be withdrawn")
    if user.id not in (item.created_by, item.owner_id):
        raise Forbidden("Only the author or owner can withdraw this item")
    item.state = "draft"
    for approval in db.scalars(select(Approval).where(Approval.object_id == item.id, Approval.status == "pending")):
        approval.status = "withdrawn"
    audit(db, f"{kind}.withdraw", user=user, object_type=kind, object_id=item.id, object_name=item.name)


def decide(db: Session, approval: Approval, user: UserAccount, approve: bool, note: str) -> None:
    if approval.status != "pending":
        raise Conflict("This request was already decided")
    item = db.get(MODELS[approval.object_type], approval.object_id)
    if user.id in (approval.requested_by, item.created_by, item.edited_by):
        raise Forbidden("You cannot approve your own change")
    if not approve and not note.strip():
        raise Invalid("Say what needs to change", field="note")
    if approve and approval.object_type == "indicator":
        values = {n: getattr(item, n) for n in INDICATOR_FIELDS}
        validate_indicator(db, values, [target_out(t) for t in item.targets])
    now = utcnow()
    approval.status, approval.decided_by, approval.decided_at, approval.note = (
        "approved" if approve else "rejected", user.id, now, note,
    )  # fmt: skip
    if approve:
        model = MODELS[approval.object_type]
        for old in db.scalars(select(model).where(model.key == item.key, model.state == "approved")):
            old.state = "retired"
        item.state, item.approved_by, item.approved_at = "approved", user.id, now
    else:
        item.state = "draft"
    word = "approved" if approve else "returned for changes"
    notify(db, [approval.requested_by, item.owner_id], "approval", f"{approval.title} was {word}", note, _link(approval.object_type, item))
    audit(
        db, f"{approval.object_type}.{'approve' if approve else 'reject'}", user=user,
        object_type=approval.object_type, object_id=item.id, object_name=approval.title, detail={"note": note},
    )  # fmt: skip
    if approve and item.version > 1:
        owners = {d["owner_id"] for d in where_used(db, item.slug)["dashboards"]} - {user.id}
        notify(
            db, owners, "definition", f"{item.name} has a new version",
            f"Version {item.version} is now used in your dashboards.", _link(approval.object_type, item),
        )  # fmt: skip


def _link(kind: str, item) -> str:
    return f"/glossary?term={item.key}" if kind == "term" else f"/indicators/{item.key}"


def restore(db: Session, kind: str, key: str, version: int):
    """Copies an earlier version into a new draft. The draft still needs approval."""
    model = MODELS[kind]
    old = db.scalar(select(model).where(model.key == key, model.version == version))
    if not old:
        raise NotFound()
    if kind == "term":
        values = {n: getattr(old, n) for n in TERM_FIELDS}
        return save_term(db, values, [{"field_id": m.field_id, "preferred": m.preferred} for m in old.mappings], key)
    return save_indicator(db, {n: getattr(old, n) for n in INDICATOR_FIELDS}, [target_out(t) for t in old.targets], key)


def versions(db: Session, kind: str, key: str) -> list[dict]:
    model, names = MODELS[kind], TERM_FIELDS if kind == "term" else INDICATOR_FIELDS
    rows = list(db.scalars(select(model).where(model.key == key).order_by(model.version)))
    if not rows:
        raise NotFound()
    people = {u.id: u.display_name for u in db.scalars(select(UserAccount))}

    def snapshot(row):
        values = {n: getattr(row, n) for n in names}
        if kind == "term":
            values["mappings"] = sorted(m.field_id + ("*" if m.preferred else "") for m in row.mappings)
        else:
            values["targets"] = [target_out(t) for t in row.targets]
        return values

    found, before = [], None
    for row in rows:
        now = snapshot(row)
        changes = [{"field": n, "old": before[n], "new": now[n]} for n in now if before and before[n] != now[n]]
        found.append(
            {
                "id": row.id, "version": row.version, "state": row.state, "changes": changes,
                "author": people.get(row.created_by, ""), "created_at": row.created_at,
                "approver": people.get(row.approved_by, ""), "approved_at": row.approved_at,
            }
        )  # fmt: skip
        before = now
    return found[::-1]


# --- Output -----------------------------------------------------------------


def target_out(target: IndicatorTarget) -> dict:
    names = ("target", "critical", "dimension", "dimension_value", "valid_from", "valid_to")
    return {n: getattr(target, n) for n in names}


def term_out(term: GlossaryTerm, fields: dict | None = None) -> dict:
    return {
        "id": term.id, "key": term.key, "slug": term.slug, "version": term.version, "state": term.state,
        **{n: getattr(term, n) for n in TERM_FIELDS},
        "source": term.source, "confidence": term.confidence, "row_version": term.row_version,
        "created_by": term.created_by, "updated_at": term.updated_at,
        "mappings": [
            {"field_id": m.field_id, "preferred": m.preferred, **((fields or {}).get(m.field_id) or {})}
            for m in term.mappings
        ],
    }  # fmt: skip


def field_names(db: Session) -> dict[str, dict]:
    rows = db.execute(select(Field, Dataset).join(Dataset).where(Dataset.selected.is_(True)))
    return {
        f.id: {
            "field": f.path, "field_label": f.label, "dataset": d.path, "dataset_label": d.label,
            "dataset_id": d.id, "data_type": f.data_type, "removed": f.removed,
        }
        for f, d in rows
    }  # fmt: skip


def indicator_out(db: Session, item: Indicator, names: dict[str, str] | None = None) -> dict:
    if names is None:
        names = {t.slug: t.name for t in db.scalars(select(GlossaryTerm).where(GlossaryTerm.state == "approved"))}
    return {
        "id": item.id, "key": item.key, "slug": item.slug, "version": item.version, "state": item.state,
        **{n: getattr(item, n) for n in INDICATOR_FIELDS},
        "formula_text": formula.to_text(formula.parse(item.formula), lambda s: names.get(s, s)),
        "targets": [target_out(t) for t in item.targets], "row_version": item.row_version,
        "created_by": item.created_by, "updated_at": item.updated_at,
    }  # fmt: skip


# --- Where used -------------------------------------------------------------


def plan_slugs(plan: dict | None) -> set[str]:
    if not plan:
        return set()
    found = set(plan.get("dimensions") or []) | {f["term"] for f in plan.get("filters") or []}
    return found | {m.get("indicator") or m.get("term") for m in plan.get("measures") or []}


def where_used(db: Session, slug: str) -> dict:
    """KPIs, dashboards and reports that depend on a term or indicator, directly or through a KPI."""
    active = list(db.scalars(select(Indicator).where(Indicator.state != "retired")))
    indicators = {
        i.slug: i for i in active if slug in formula.terms(formula.parse(i.formula)) or slug in (i.breakdowns or [])
    }
    wanted = {slug, *indicators}
    dashboards = []
    for board in db.scalars(select(Dashboard)):
        published = db.scalar(
            select(DashboardVersion).where(
                DashboardVersion.dashboard_id == board.id, DashboardVersion.version == board.published_version
            )
        )
        plans = [t.plan for t in board.tiles] + [t["plan"] for t in (published.content["tiles"] if published else [])]
        filters = set((board.filters or {}).get("terms") or [])
        if any(plan_slugs(p) & wanted for p in plans) or slug in filters:
            dashboards.append({"id": board.id, "name": board.name, "owner_id": board.owner_id, "published": bool(published)})
    reports = [
        {"id": r.id, "name": r.title}
        for r in db.scalars(select(ReportRequest).where(ReportRequest.saved.is_(True)))
        if any(plan_slugs(t.get("plan")) & wanted for t in (r.content or {}).get("tiles", []))
    ]
    return {
        "indicators": [{"key": i.key, "name": i.name, "kind": i.kind, "state": i.state} for i in indicators.values()],
        "dashboards": dashboards,
        "reports": reports,
    }


def search_terms(db: Session, text: str) -> list[GlossaryTerm]:
    """Newest version of each term that matches by name, synonym, definition or mapped field."""
    newest = (
        select(GlossaryTerm.key, func.max(GlossaryTerm.version).label("version"))
        .where(GlossaryTerm.state != "retired")
        .group_by(GlossaryTerm.key)
        .subquery()
    )
    query = select(GlossaryTerm).join(
        newest, (GlossaryTerm.key == newest.c.key) & (GlossaryTerm.version == newest.c.version)
    )
    text = text.strip().lower()
    rows = list(db.scalars(query.order_by(GlossaryTerm.name)))
    if not text:
        return rows
    matching = set(
        db.scalars(
            select(TermMapping.term_id)
            .join(Field)
            .where(or_(Field.path.icontains(text, autoescape=True), Field.label.icontains(text, autoescape=True)))
        )
    )
    return [
        t for t in rows
        if text in t.name.lower() or text in t.definition.lower() or t.id in matching
        or any(text in s.lower() for s in t.synonyms or [])
    ]  # fmt: skip


# --- Import and export ------------------------------------------------------

SHEET = ["Name", "Type", "Definition", "Domain", "Owner email", "Synonyms", "Examples", "Aggregation", "Unit"]
SHEET_TYPES = {"csv": "text/csv; charset=utf-8", "json": "application/json", "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"}


def _safe(value) -> str:
    text = str(value or "")
    return "'" + text if text[:1] in "=+-@\t\r" else text


def _header_key(value: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", str(value).lower())


def _cell(value) -> str:
    if value is None:
        return ""
    if isinstance(value, list):
        return "; ".join(_cell(item) for item in value if _cell(item))
    return str(value).strip().removeprefix("'")


def write_sheet(headers: list[str], rows: list[list], form: str) -> bytes:
    """Writes a glossary sheet. CSV and Excel cells that look like formulas are stored as text."""
    if form == "json":
        payload = [{header: "" if index >= len(row) or row[index] is None else row[index] for index, header in enumerate(headers)} for row in rows]
        return json.dumps(payload, ensure_ascii=False, indent=2).encode()
    safe_rows = [[_safe(value) for value in row] for row in rows]
    if form == "csv":
        buffer = io.StringIO()
        csv.writer(buffer).writerows([headers, *safe_rows])
        return buffer.getvalue().encode("utf-8-sig")
    from openpyxl import Workbook

    book = Workbook()
    for row in [headers, *safe_rows]:
        book.active.append(row)
    output = io.BytesIO()
    book.save(output)
    return output.getvalue()


def read_sheet(name: str, content: bytes, headers: list[str], limit: int = 5000) -> list[tuple[int, list[str]]]:
    """Reads CSV, Excel or JSON into rows that follow the template columns."""
    if len(content) > 5_000_000:
        raise Invalid("The file is larger than 5 MB")
    lowered = name.lower()
    if lowered.endswith(".json"):
        try:
            payload = json.loads(content.decode("utf-8-sig"))
        except (UnicodeDecodeError, json.JSONDecodeError) as error:
            raise Invalid("This JSON file cannot be read") from error
        if isinstance(payload, dict):
            payload = next((payload[key] for key in ("terms", "items", "rows", "fields") if isinstance(payload.get(key), list)), None)
        if not isinstance(payload, list):
            raise Invalid("The JSON file must be a list of rows, or an object with a terms or fields list")
        wanted = {_header_key(header): header for header in headers}
        found = []
        for number, item in enumerate(payload, start=1):
            if not isinstance(item, dict):
                raise Invalid(f"Row {number} must be an object")
            values = {wanted[_header_key(key)]: _cell(value) for key, value in item.items() if _header_key(key) in wanted}
            found.append((number, [values.get(header, "") for header in headers]))
        rows = found
    else:
        if lowered.endswith(".csv"):
            try:
                table = list(csv.reader(io.StringIO(content.decode("utf-8-sig"))))
            except UnicodeDecodeError as error:
                raise Invalid("Save the file as UTF-8 and try again") from error
        elif lowered.endswith(".xlsx") and content[:2] == b"PK":
            from openpyxl import load_workbook

            try:
                sheet = load_workbook(io.BytesIO(content), read_only=True, data_only=True).active
                table = [["" if value is None else str(value) for value in row] for row in sheet.iter_rows(values_only=True)]
            except Exception as error:
                raise Invalid("This Excel file cannot be read") from error
        else:
            raise Invalid("Choose a CSV, Excel (.xlsx) or JSON file")
        if not table or [_header_key(cell) for cell in table[0][: len(headers)]] != [_header_key(header) for header in headers]:
            raise Invalid("The first row must match the template: " + ", ".join(headers))
        rows = [(number, [_cell(cell) for cell in (row + [""] * len(headers))[: len(headers)]]) for number, row in enumerate(table[1:], start=2)]
    if len(rows) > limit:
        raise Invalid(f"Import up to {limit:,} rows at a time")
    return [(number, cells) for number, cells in rows if any(cells)]


def export_terms(db: Session, form: str, template: bool = False) -> bytes:
    people = {u.id: u.email for u in db.scalars(select(UserAccount))}
    rows = [["Scrapped units", "measure", "Units rejected in production", "Quality", "owner@example.com",
             "scrap; rejects", "", "sum", "number"]]  # fmt: skip
    if not template:
        rows = [
            [t.name, t.kind, t.definition, t.domain, people.get(t.owner_id, ""), "; ".join(t.synonyms or []),
             t.examples, t.aggregation or "", t.unit]
            for t in search_terms(db, "")
        ]  # fmt: skip
    return write_sheet(SHEET, rows, form)


def read_import(db: Session, name: str, content: bytes) -> list[dict]:
    """Checks every row. Nothing is saved here."""
    people = {u.email.lower(): u.id for u in db.scalars(select(UserAccount))}
    taken = set(db.scalars(select(GlossaryTerm.slug))) | set(db.scalars(select(Indicator.slug)))
    found = []
    for number, cells in read_sheet(name, content, SHEET):
        name_, kind, definition, domain, owner, synonyms, examples, aggregation, unit = cells
        values = {
            "name": name_, "kind": kind.lower() or "measure", "definition": definition, "domain": domain,
            "owner_id": people.get(owner.lower()), "synonyms": [s.strip() for s in synonyms.split(";") if s.strip()],
            "examples": examples, "aggregation": aggregation.lower() or None, "unit": unit,
        }  # fmt: skip
        errors = []
        if owner and not values["owner_id"]:
            errors.append(f"No user has the address {owner}")
        try:
            validate_term(db, values)
            slug = slugify(name_)
            if slug in taken:
                errors.append("This name already exists")
            taken.add(slug)
        except Invalid as error:
            if not (errors and "Owner" in error.detail):
                errors.append(error.detail)
        found.append({"row": number, "values": values, "errors": errors})
    return found
