"""Connections: secrets, dataset selection, metadata sync, health and profiling."""

import re
from datetime import date, datetime

from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from ..audit import system_event
from ..connectors.base import DatasetInfo, FieldInfo
from ..connectors.registry import breaker, connector_for
from ..db import utcnow
from ..errors import AppError, Invalid, SourceUnavailable
from ..models import Connection, Dataset, Field, GlossaryTerm, TermMapping
from ..security.rbac import ADMIN
from ..security.secrets import secret_store
from .definitions import read_sheet, where_used, write_sheet
from .notify import notify, users_with_role

PERSONAL = re.compile(r"(e_?mail|phone|mobile|first_?name|last_?name|full_?name|(customer|supervisor|employee|operator)[._]?name|address|birth|ssn|passport)", re.I)
PROFILE_SAMPLE = 100_000


def label_for(path: str) -> str:
    words = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", " ", path.split("#")[-1].split(".")[-1]).replace("_", " ")
    if "." in path:
        words = f"{path.split('.')[-2].replace('_', ' ')} {words}"
    return words.strip().capitalize()


def save_secret(connection: Connection, secret: str) -> None:
    connection.secret_ref = secret_store().put(f"connection-{connection.id}", secret, connection.secret_expires_at)


def _guess_time_field(fields: list[FieldInfo]) -> str | None:
    return next((f.path for f in fields if f.data_type in ("date", "datetime")), None)


def _apply_metadata(dataset: Dataset, info: DatasetInfo) -> list[tuple[Field, str]]:
    """Updates fields from the source. Returns fields that were removed or changed type."""
    known = {f.path: f for f in dataset.fields}
    changes = []
    for position, item in enumerate(info.fields):
        existing = known.pop(item.path, None)
        if existing is None:
            dataset.fields.append(
                Field(
                    path=item.path, label=label_for(item.path), data_type=item.data_type, source_type=item.source_type,
                    description=item.description, position=position,
                    sensitivity="personal" if PERSONAL.search(item.path) else "internal",
                )
            )  # fmt: skip
            continue
        existing.position, existing.removed = position, False
        if existing.data_type != item.data_type and "data_type" not in existing.manual:
            changes.append((existing, f"changed type from {existing.data_type} to {item.data_type}"))
            existing.data_type = item.data_type
        existing.source_type = item.source_type
        if item.description and "description" not in existing.manual:
            existing.description = item.description
    for missing in known.values():
        if not missing.removed:
            missing.removed = True
            changes.append((missing, "was removed from the source"))
    if info.description and "description" not in dataset.manual:
        dataset.description = info.description
    if "time_field_path" not in dataset.manual:
        dataset.time_field_path = _guess_time_field(info.fields)
    return changes


def select_datasets(db: Session, connection: Connection, paths: list[str]) -> dict:
    """Makes exactly these datasets available. Anything left out becomes invisible everywhere."""
    if len(paths) > 500:
        raise Invalid("Select up to 500 datasets")
    connector = connector_for(connection)
    existing = {
        d.path: d
        for d in db.scalars(
            select(Dataset).where(Dataset.connection_id == connection.id).options(selectinload(Dataset.fields))
        )
    }
    added = []
    for path in dict.fromkeys(paths):
        dataset = existing.get(path)
        if dataset and dataset.selected:
            continue
        info = next(iter(connector.discover(path)), None)
        if not info or not info.fields:
            raise Invalid(f"{path} was not found in the source or has no fields")
        if not dataset:
            dataset = Dataset(connection_id=connection.id, path=path, label=label_for(info.label), kind=info.kind)
            db.add(dataset)
        _apply_metadata(dataset, info)
        dataset.selected, dataset.last_refresh_at = True, utcnow()
        added.append(dataset)
    removed = [d for p, d in existing.items() if d.selected and p not in paths]
    for dataset in removed:
        dataset.selected = False
    db.flush()
    return {"added": added, "removed": removed}


def record_health(db: Session, connection: Connection, error: str = "") -> None:
    before = connection.status
    connection.status, connection.status_message = ("failing" if error else "active"), error
    connection.checked_at = utcnow()
    link = f"/connections/{connection.id}"
    if error and before != "failing":
        system_event(db, "error", "connector", f"{connection.name} is not responding: {error}", link=link)
        notify(db, {connection.owner_id, *users_with_role(db, ADMIN)}, "connection", f"{connection.name} is not responding", error, link)
    elif not error and before == "failing":
        system_event(db, "info", "connector", f"{connection.name} is responding again", link=link)


def check_health(db: Session, connection: Connection) -> None:
    results = connector_for(connection).test()
    failed = next((r for r in results if r.status == "failed"), None)
    if not failed:
        breaker.reset(connection.id)
    record_health(db, connection, f"{failed.name}: {failed.message}" if failed else "")


def sync_connection(db: Session, connection: Connection) -> dict:
    """Reads metadata again and warns owners when a field in use was removed or changed type."""
    datasets = list(
        db.scalars(
            select(Dataset)
            .where(Dataset.connection_id == connection.id, Dataset.selected.is_(True))
            .options(selectinload(Dataset.fields))
        )
    )
    link = f"/connections/{connection.id}"
    try:
        connector = connector_for(connection)
        found = {d.path: next(iter(connector.discover(d.path)), None) for d in datasets}
    except AppError as error:
        record_health(db, connection, error.detail)
        raise
    changed = 0
    for dataset in datasets:
        info = found[dataset.path]
        changes = _apply_metadata(dataset, info or DatasetInfo(dataset.path, dataset.label, dataset.kind))
        if info:
            dataset.last_refresh_at = utcnow()
        for item, what in changes:
            changed += 1
            message = f"{item.label} in {dataset.label} {what}"
            system_event(db, "warning", "sync", message, link=link)
            terms = db.scalars(select(GlossaryTerm).join(TermMapping).where(TermMapping.field_id == item.id, GlossaryTerm.state == "approved"))
            for term in terms:
                usage = where_used(db, term.slug)
                owners = {term.owner_id, *(d["owner_id"] for d in usage["dashboards"])}
                notify(db, owners, "schema", f"A field you use changed: {message}", f"It is used by the term {term.name}.", f"/glossary?term={term.key}")
    connection.last_sync_at = utcnow()
    record_health(db, connection)
    system_event(db, "info", "sync", f"{connection.name}: {len(datasets)} datasets read, {changed} changes", link=link)
    return {"datasets": len(datasets), "changes": changed}


def _parse_day(value) -> date | None:
    try:
        return datetime.fromisoformat(str(value)).date()
    except (TypeError, ValueError):
        return None


def time_grain(statistics: dict | None) -> str | None:
    """Estimates how often rows appear from the date range and number of distinct dates."""
    if not statistics:
        return None
    first, last, count = _parse_day(statistics.get("min")), _parse_day(statistics.get("max")), statistics.get("distinct") or 0
    if not first or not last or count < 2:
        return None
    gap = (last - first).days / (count - 1)
    return "day" if gap < 4 else "week" if gap < 15 else "month" if gap < 60 else "quarter" if gap < 200 else "year"


def quality_warnings(dataset: Dataset, profile: dict) -> list[str]:
    warnings = []
    if not profile["row_count"]:
        return ["The dataset is empty"]
    if profile["sampled"]:
        warnings.append("Statistics come from a sample because the table is large")
    for item in dataset.fields:
        statistics = profile["fields"].get(item.path)
        if not statistics or item.removed:
            continue
        if statistics["null_rate"] >= 0.2:
            warnings.append(f"{item.label} is empty in {statistics['null_rate']:.0%} of rows")
    return warnings[:10]


def profile_dataset(db: Session, dataset: Dataset) -> dict:
    connection = db.get(Connection, dataset.connection_id)
    active = [f for f in dataset.fields if not f.removed]
    infos = [FieldInfo(f.path, f.data_type) for f in active]
    try:
        profile = connector_for(connection).profile(dataset.path, infos, PROFILE_SAMPLE)
    except SourceUnavailable as error:
        system_event(db, "error", "profiling", f"{dataset.label} could not be profiled: {error.detail}", link=f"/connections/{connection.id}")
        raise
    for item in active:
        statistics = profile["fields"].get(item.path)
        if statistics and item.sensitivity in ("personal", "restricted"):
            statistics["min"] = statistics["max"] = None
        item.profile = statistics
    profile["grain"] = time_grain(profile["fields"].get(dataset.time_field_path or ""))
    profile["warnings"] = quality_warnings(dataset, profile)
    dataset.profile = {k: v for k, v in profile.items() if k != "fields"}
    dataset.profiled_at = utcnow()
    return dataset.profile


TECHNICAL_SHEET = [
    "Connection", "Dataset", "Dataset name", "Dataset description", "Dataset sensitivity", "Time field",
    "Field", "Field name", "Type", "Description", "Unit", "Sensitivity", "Valid values",
]  # fmt: skip
SENSITIVITIES = ("public", "internal", "personal", "restricted")
FIELD_TYPES = ("string", "integer", "number", "date", "datetime", "boolean")
DATASET_COLUMNS = {"label": 2, "description": 3, "sensitivity": 4, "time_field_path": 5}
FIELD_COLUMNS = {"label": 7, "data_type": 8, "description": 9, "unit": 10, "sensitivity": 11, "valid_values": 12}
GOVERNANCE = {"sensitivity"}


def _technical_rows(db: Session, template: bool) -> list[list[str]]:
    datasets = list(db.scalars(select(Dataset).where(Dataset.selected.is_(True)).options(selectinload(Dataset.fields)).order_by(Dataset.label)))
    connections = {item.id: item.name for item in db.scalars(select(Connection))}
    rows = []
    for dataset in datasets:
        for field in dataset.fields:
            if field.removed:
                continue
            rows.append([
                connections.get(dataset.connection_id, ""), dataset.path, dataset.label, dataset.description, dataset.sensitivity,
                dataset.time_field_path or "", field.path, field.label, field.data_type, field.description, field.unit,
                field.sensitivity, "; ".join(field.valid_values or []),
            ])  # fmt: skip
            if template:
                return rows
    if rows:
        return rows
    return [[
        "Sample source", "manufacturing.production.daily_output", "Daily output", "Units, hours and waste", "internal",
        "output_date", "good_units", "Good units", "integer", "Finished units that passed all checks.", "units", "internal", "",
    ]]  # fmt: skip


def export_technical(db: Session, form: str, template: bool = False) -> bytes:
    return write_sheet(TECHNICAL_SHEET, _technical_rows(db, template), form)


def _same(current, wanted: str) -> bool:
    if isinstance(current, list):
        return "; ".join(current) == wanted
    return (current or "") == wanted


def read_technical(db: Session, name: str, content: bytes, permissions: set[str]) -> list[dict]:
    """Checks each row against the selected datasets. Empty cells keep the current value."""
    steward = "glossary.edit" in permissions
    admin = "platform.manage" in permissions
    datasets = list(db.scalars(select(Dataset).where(Dataset.selected.is_(True)).options(selectinload(Dataset.fields))))
    connections = {item.id: item.name for item in db.scalars(select(Connection))}
    found = []
    planned_datasets: dict[str, dict] = {}
    for number, cells in read_sheet(name, content, TECHNICAL_SHEET):
        errors = []
        connection, path, field_path = cells[0], cells[1], cells[6]
        matches = [item for item in datasets if item.path.lower() == path.lower() and (not connection or connections.get(item.connection_id, "").lower() == connection.lower())]
        if not path:
            errors.append("Dataset is required")
            dataset = None
        elif not matches:
            errors.append("No selected dataset matches this connection and path")
            dataset = None
        elif len(matches) > 1:
            errors.append("More than one dataset uses this path. Add the connection name.")
            dataset = None
        else:
            dataset = matches[0]
        field = None
        if dataset and field_path:
            field = next((item for item in dataset.fields if not item.removed and item.path.lower() == field_path.lower()), None)
            if not field:
                errors.append("This field is not in the dataset")
        dataset_changes, field_changes = {}, {}
        if dataset:
            for attribute, index in DATASET_COLUMNS.items():
                wanted = cells[index]
                if not wanted or _same(getattr(dataset, attribute), wanted):
                    continue
                if attribute in GOVERNANCE and not (steward or admin):
                    errors.append("You cannot change sensitivity")
                elif attribute not in GOVERNANCE and not steward:
                    errors.append("Only a Data Steward can change dataset descriptions")
                else:
                    dataset_changes[attribute] = wanted
            if "sensitivity" in dataset_changes and dataset_changes["sensitivity"] not in SENSITIVITIES:
                errors.append("Choose a dataset sensitivity from the list")
            if "time_field_path" in dataset_changes and not any(item.path == dataset_changes["time_field_path"] and item.data_type in ("date", "datetime") for item in dataset.fields):
                errors.append("Choose a date field from this dataset")
            if "label" in dataset_changes and len(dataset_changes["label"]) > 300:
                errors.append("The dataset name is longer than 300 characters")
            earlier = planned_datasets.get(dataset.id, {})
            for attribute, value in dataset_changes.items():
                if attribute in earlier and earlier[attribute] != value:
                    errors.append("This dataset has a different value on an earlier row")
            if not errors:
                planned_datasets[dataset.id] = {**earlier, **dataset_changes}
        if field:
            for attribute, index in FIELD_COLUMNS.items():
                wanted = cells[index]
                if attribute == "valid_values":
                    wanted_value = [part.strip() for part in wanted.split(";") if part.strip()] if wanted else None
                    if wanted_value is None or wanted_value == (field.valid_values or []):
                        continue
                    change = wanted_value
                else:
                    if not wanted or _same(getattr(field, attribute), wanted):
                        continue
                    change = wanted
                if attribute in GOVERNANCE and not (steward or admin):
                    errors.append("You cannot change sensitivity")
                elif attribute not in GOVERNANCE and not steward:
                    errors.append("Only a Data Steward can change field descriptions")
                else:
                    field_changes[attribute] = change
            if "sensitivity" in field_changes and field_changes["sensitivity"] not in SENSITIVITIES:
                errors.append("Choose a field sensitivity from the list")
            if "data_type" in field_changes and field_changes["data_type"] not in FIELD_TYPES:
                errors.append("Choose a type from the list")
            if "label" in field_changes and len(field_changes["label"]) > 300:
                errors.append("The field name is longer than 300 characters")
            if "unit" in field_changes and len(field_changes["unit"]) > 40:
                errors.append("The unit is longer than 40 characters")
        label = " / ".join(part for part in ((dataset.label if dataset else path), (field.label if field else field_path)) if part)
        found.append({
            "row": number, "errors": errors,
            "changes": bool(dataset_changes or field_changes),
            "values": {"name": label or path, "dataset_id": dataset.id if dataset else None, "field_id": field.id if field else None,
                       "dataset": dataset_changes, "field": field_changes},
        })  # fmt: skip
    return found


def apply_technical(db: Session, rows: list[dict]) -> int:
    saved = 0
    datasets: dict[str, dict] = {}
    for row in rows:
        if row["errors"]:
            continue
        values = row["values"]
        if not values["dataset"] and not values["field"]:
            continue
        if values["dataset"]:
            datasets.setdefault(values["dataset_id"], {}).update(values["dataset"])
        if values["field"]:
            item = db.get(Field, values["field_id"])
            for attribute, value in values["field"].items():
                setattr(item, attribute, value)
            item.manual = sorted({*item.manual, *values["field"]})
        saved += 1
    for dataset_id, changes in datasets.items():
        item = db.get(Dataset, dataset_id)
        for attribute, value in changes.items():
            setattr(item, attribute, value)
        item.manual = sorted({*item.manual, *changes})
    db.flush()
    return saved
