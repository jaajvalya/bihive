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
from .definitions import where_used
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
