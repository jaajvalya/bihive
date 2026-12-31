"""Connectors, connections, dataset selection and the technical glossary."""

from datetime import datetime
from typing import Literal

from fastapi import APIRouter, Depends, File, Request, Response, UploadFile
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.orm import selectinload

from ..connectors.registry import CATALOGUE, breaker, build, connector_for, connector_info
from ..errors import Conflict, Forbidden, Invalid, SourceUnavailable
from ..jobs import enqueue
from ..models import Connection, Dashboard, DashboardVersion, Dataset, DatasetJoin, UserAccount
from ..models import Field as FieldRow
from ..security.secrets import secret_store
from ..services import sources as source_service
from ..services.definitions import SHEET_TYPES, plan_slugs
from ..services.sources import record_health, save_secret, select_datasets
from .common import Actor, check_version, current, find, once, refuse, require

router = APIRouter(tags=["Data sources"])
admin = require("platform.manage")


class ConnectionIn(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    connector: str
    config: dict = Field(default_factory=dict)
    secret: str = ""
    secret_expires_at: datetime | None = None
    owner_id: str | None = None
    sync_every_hours: int = Field(default=24, ge=1, le=168)


class Selection(BaseModel):
    paths: list[str]


class DatasetIn(BaseModel):
    label: str | None = None
    description: str | None = None
    sensitivity: str | None = None
    time_field_path: str | None = None
    export_allowed: bool | None = None
    expected_refresh_hours: int | None = Field(default=None, ge=1, le=8760)


class FieldIn(BaseModel):
    label: str | None = None
    description: str | None = None
    unit: str | None = None
    data_type: str | None = None
    valid_values: list[str] | None = None
    sensitivity: str | None = None


class JoinIn(BaseModel):
    left_dataset_id: str
    right_dataset_id: str
    keys: list[tuple[str, str]] = Field(min_length=1, max_length=5)
    cardinality: str = "many_to_one"


SENSITIVITIES = ("public", "internal", "personal", "restricted")
TYPES = ("string", "integer", "number", "date", "datetime", "boolean")


def _out(db, item: Connection) -> dict:
    owner = db.get(UserAccount, item.owner_id) if item.owner_id else None
    count = db.scalar(select(func.count()).select_from(Dataset).where(Dataset.connection_id == item.id, Dataset.selected.is_(True)))
    names = ("id", "name", "connector", "config", "status", "status_message", "checked_at", "last_sync_at", "sync_every_hours", "secret_expires_at", "row_version", "owner_id")
    label = next((c["name"] for c in CATALOGUE if c["id"] == item.connector), "Sample source")
    return {**{n: getattr(item, n) for n in names}, "connector_name": label, "owner": owner.display_name if owner else "", "datasets": count, "has_secret": bool(item.secret_ref)}


def _check_config(info: dict, body: ConnectionIn, *, need_secret: bool) -> dict:
    names = {f["name"] for f in info["fields"]}
    for item in info["fields"]:
        if item["required"] and not str(body.config.get(item["name"], "")).strip():
            raise Invalid(f"{item['label']} is required", field=item["name"])
    if need_secret and not body.secret:
        raise Invalid(f"{info['secret']['label']} is required", field="secret")
    return {k: str(v).strip() for k, v in body.config.items() if k in names}


@router.get("/connectors")
def connectors(actor: Actor = Depends(admin)):
    return {"items": CATALOGUE}


@router.get("/connections")
def list_connections(actor: Actor = Depends(admin)):
    return {"items": [_out(actor.db, c) for c in actor.db.scalars(select(Connection).order_by(Connection.name))]}


@router.post("/connections/test")
def test_new(body: ConnectionIn, actor: Actor = Depends(admin)):
    """Tests details before they are saved."""
    config = _check_config(connector_info(body.connector), body, need_secret=True)
    return {"checks": _run_test(body.connector, config, body.secret)}


def _run_test(connector: str, config: dict, secret: str) -> list[dict]:
    try:
        return [c.as_dict() for c in build(connector, config, secret).test()]
    except SourceUnavailable as error:
        return [{"name": "Settings", "status": "failed", "message": error.detail, "next_step": "Correct the connection details."}]


@router.post("/connections", status_code=201)
def create_connection(body: ConnectionIn, request: Request, actor: Actor = Depends(admin)):
    def make():
        info = connector_info(body.connector)
        config = _check_config(info, body, need_secret=True)
        if actor.db.scalar(select(Connection).where(Connection.name == body.name)):
            raise Conflict("A connection with this name exists", field="name")
        checks = _run_test(body.connector, config, body.secret)
        failed = next((c for c in checks if c["status"] == "failed"), None)
        if failed:
            raise Invalid(f"{failed['name']}: {failed['message']}", checks=checks)
        item = Connection(
            name=body.name, connector=body.connector, config=config, secret_expires_at=body.secret_expires_at,
            owner_id=body.owner_id or actor.user.id, sync_every_hours=body.sync_every_hours, status="active",
        )  # fmt: skip
        actor.db.add(item)
        actor.db.flush()
        save_secret(item, body.secret)
        actor.audit("connection.create", object_type="connection", object_id=item.id, object_name=item.name, detail={"connector": item.connector, "config": config})
        actor.db.flush()
        return {**_out(actor.db, item), "checks": checks}

    return once(request, actor, make)


@router.get("/connections/{item_id}")
def get_connection(item_id: str, actor: Actor = Depends(admin)):
    return _out(actor.db, find(actor.db, Connection, item_id))


@router.put("/connections/{item_id}")
def update_connection(item_id: str, body: ConnectionIn, request: Request, actor: Actor = Depends(admin)):
    item = find(actor.db, Connection, item_id)
    check_version(request, item)
    before = {"name": item.name, "config": item.config, "owner_id": item.owner_id}
    if not item.connector.startswith("sample_"):
        item.config = _check_config(connector_info(item.connector), body, need_secret=False)
        if body.secret:
            item.secret_expires_at = body.secret_expires_at
            save_secret(item, body.secret)
    item.name, item.owner_id, item.sync_every_hours = body.name, body.owner_id or item.owner_id, body.sync_every_hours
    breaker.reset(item.id)
    after = {"name": item.name, "config": item.config, "owner_id": item.owner_id, "secret_replaced": bool(body.secret)}
    actor.audit("connection.update", object_type="connection", object_id=item.id, object_name=item.name, detail={"old": before, "new": after})
    actor.db.flush()
    return _out(actor.db, item)


def _boards_using(actor: Actor, dataset_ids: set[str]) -> list[str]:
    """Published dashboards whose tiles read these datasets."""
    from ..engine import formula
    from ..engine.resolve import Catalog

    catalog = Catalog(actor.db)
    names = []
    query = select(Dashboard, DashboardVersion).join(
        DashboardVersion, (DashboardVersion.dashboard_id == Dashboard.id) & (DashboardVersion.version == Dashboard.published_version)
    )
    for board, version in actor.db.execute(query):
        slugs = set().union(*(plan_slugs(t["plan"]) for t in version.content["tiles"])) if version.content["tiles"] else set()
        for slug in list(slugs):
            if slug in catalog.indicators:
                slugs |= set(formula.terms(formula.parse(catalog.indicators[slug].formula)))
        used = {f[1].id for s in slugs if s in catalog.terms for f in catalog.mapped_fields(s)[:1]}
        if used & dataset_ids:
            names.append(board.name)
    return sorted(names)


@router.delete("/connections/{item_id}", status_code=204)
def delete_connection(item_id: str, actor: Actor = Depends(admin)):
    item = find(actor.db, Connection, item_id)
    datasets = set(actor.db.scalars(select(Dataset.id).where(Dataset.connection_id == item.id)))
    boards = _boards_using(actor, datasets)
    if boards:
        raise Conflict("Published dashboards use this connection: " + ", ".join(boards), dashboards=boards)
    actor.audit("connection.delete", object_type="connection", object_id=item.id, object_name=item.name)
    secret = item.secret_ref
    actor.db.delete(item)
    actor.db.flush()
    if secret:
        secret_store().delete(secret)


@router.post("/connections/{item_id}/test")
def test_connection(item_id: str, actor: Actor = Depends(admin)):
    item = find(actor.db, Connection, item_id)
    secret = secret_store().get(item.secret_ref) if item.secret_ref else ""
    checks = _run_test(item.connector, item.config, secret)
    failed = next((c for c in checks if c["status"] == "failed"), None)
    if not failed:
        breaker.reset(item.id)
    record_health(actor.db, item, f"{failed['name']}: {failed['message']}" if failed else "")
    return {"checks": checks}


@router.get("/connections/{item_id}/browse")
def browse(item_id: str, path: str = "", actor: Actor = Depends(admin)):
    item = find(actor.db, Connection, item_id)
    chosen = set(actor.db.scalars(select(Dataset.path).where(Dataset.connection_id == item.id, Dataset.selected.is_(True))))
    found = connector_for(item).discover(path or None)
    return {
        "items": [
            {"path": d.path, "label": d.label, "kind": d.kind, "description": d.description, "selected": d.path in chosen,
             "fields": [{"path": f.path, "type": f.data_type} for f in d.fields]}
            for d in found
        ],
        "selected": sorted(chosen),
    }  # fmt: skip


@router.get("/connections/{item_id}/datasets")
def connection_datasets(item_id: str, actor: Actor = Depends(admin)):
    item = find(actor.db, Connection, item_id)
    rows = actor.db.scalars(select(Dataset).where(Dataset.connection_id == item.id, Dataset.selected.is_(True)).options(selectinload(Dataset.fields)).order_by(Dataset.path))
    return {"items": [_dataset_out(actor, d) for d in rows]}


@router.put("/connections/{item_id}/selection")
def set_selection(item_id: str, body: Selection, actor: Actor = Depends(admin)):
    item = find(actor.db, Connection, item_id)
    keep = set(body.paths)
    leaving = {d.id for d in actor.db.scalars(select(Dataset).where(Dataset.connection_id == item.id, Dataset.selected.is_(True))) if d.path not in keep}
    boards = _boards_using(actor, leaving) if leaving else []
    if boards:
        raise Conflict("Published dashboards use the data you removed: " + ", ".join(boards), dashboards=boards)
    result = select_datasets(actor.db, item, body.paths)
    for dataset in result["added"]:
        enqueue(actor.db, "profile", {"dataset_id": dataset.id})
    detail = {"added": [d.path for d in result["added"]], "removed": [d.path for d in result["removed"]]}
    actor.audit("connection.select", object_type="connection", object_id=item.id, object_name=item.name, detail=detail)
    return detail


@router.post("/connections/{item_id}/sync", status_code=202)
def sync(item_id: str, actor: Actor = Depends(admin)):
    item = find(actor.db, Connection, item_id)
    job = enqueue(actor.db, "sync", {"connection_id": item.id})
    actor.audit("connection.sync", object_type="connection", object_id=item.id, object_name=item.name)
    return {"job_id": job.id}


# --- Technical glossary -----------------------------------------------------


def _dataset_out(actor: Actor, item: Dataset, fields: bool = False) -> dict:
    names = ("id", "path", "label", "kind", "description", "sensitivity", "time_field_path", "export_allowed", "expected_refresh_hours", "last_refresh_at", "profile", "profiled_at", "row_version", "connection_id")
    connection = actor.db.get(Connection, item.connection_id)
    result = {**{n: getattr(item, n) for n in names}, "connection": connection.name, "field_count": len([f for f in item.fields if not f.removed])}
    if fields:
        shown = ("id", "path", "label", "data_type", "source_type", "description", "unit", "valid_values", "sensitivity", "removed", "manual", "row_version")
        result["fields"] = [{**{n: getattr(f, n) for n in shown}, "profile": f.profile} for f in item.fields]
        joins = actor.db.scalars(select(DatasetJoin).where((DatasetJoin.left_dataset_id == item.id) | (DatasetJoin.right_dataset_id == item.id)))
        result["joins"] = [{"id": j.id, "left_dataset_id": j.left_dataset_id, "right_dataset_id": j.right_dataset_id, "keys": j.keys, "cardinality": j.cardinality} for j in joins]
    return result


def _reader(actor: Actor = Depends(current)) -> Actor:
    if not actor.permissions & {"glossary.view", "platform.manage"}:
        raise Forbidden()
    return actor


@router.get("/datasets")
def datasets(actor: Actor = Depends(_reader)):
    rows = actor.db.scalars(select(Dataset).where(Dataset.selected.is_(True)).options(selectinload(Dataset.fields)).order_by(Dataset.label))
    return {"items": [_dataset_out(actor, d) for d in rows]}


@router.get("/datasets/export")
def export_technical(format: Literal["csv", "xlsx", "json"] = "xlsx", template: bool = False, actor: Actor = Depends(require("glossary.view"))):
    content = source_service.export_technical(actor.db, format, template)
    name = "technical-glossary-template" if template else "technical-glossary"
    if not template:
        actor.audit("dataset.export", object_type="glossary", detail={"format": format})
    return Response(content, media_type=SHEET_TYPES[format], headers={"Content-Disposition": f'attachment; filename="{name}.{format}"'})


def _technical_editor(request: Request, actor: Actor = Depends(current)) -> Actor:
    if not actor.permissions & {"glossary.edit", "platform.manage"}:
        refuse(actor.db, actor, request, "glossary.edit")
    return actor


@router.post("/datasets/import")
async def import_technical(file: UploadFile = File(), save: bool = False, actor: Actor = Depends(_technical_editor)):
    """Shows row errors first. With save=true, correct rows update the technical glossary."""
    rows = source_service.read_technical(actor.db, file.filename or "", await file.read(5_000_001), actor.permissions)
    saved = source_service.apply_technical(actor.db, rows) if save else 0
    if save:
        actor.audit("dataset.import", object_type="glossary", object_name=file.filename or "", detail={"saved": saved, "skipped": len(rows) - saved})
    return {"rows": rows, "created": saved}


def _visible_dataset(actor: Actor, item_id: str) -> Dataset:
    item = find(actor.db, Dataset, item_id)
    if not item.selected:
        raise Conflict("This dataset is not selected for use")
    return item


@router.get("/datasets/{item_id}")
def dataset(item_id: str, actor: Actor = Depends(_reader)):
    return _dataset_out(actor, _visible_dataset(actor, item_id), fields=True)


def _editor(actor: Actor, governance: bool) -> None:
    """Stewards describe data. Sensitivity and export are also open to admins, who set access."""
    if "glossary.edit" not in actor.permissions and not (governance and "platform.manage" in actor.permissions):
        raise Forbidden()


def _edit(actor: Actor, item, changes: dict, kind: str) -> None:
    if changes.get("sensitivity") and changes["sensitivity"] not in SENSITIVITIES:
        raise Invalid("Choose a sensitivity from the list", field="sensitivity")
    if changes.get("data_type") and changes["data_type"] not in TYPES:
        raise Invalid("Choose a type from the list", field="data_type")
    before = {n: getattr(item, n) for n in changes}
    for name, value in changes.items():
        setattr(item, name, value)
    item.manual = sorted({*item.manual, *changes})
    actor.audit(f"{kind}.update", object_type=kind, object_id=item.id, object_name=item.path, detail={"old": before, "new": changes})
    actor.db.flush()


@router.put("/datasets/{item_id}")
def update_dataset(item_id: str, body: DatasetIn, request: Request, actor: Actor = Depends(current)):
    changes = body.model_dump(exclude_unset=True)
    _editor(actor, governance=set(changes) <= {"sensitivity", "export_allowed", "expected_refresh_hours"})
    item = _visible_dataset(actor, item_id)
    check_version(request, item)
    path = changes.get("time_field_path")
    if path and not any(f.path == path and f.data_type in ("date", "datetime") for f in item.fields):
        raise Invalid("Choose a date field", field="time_field_path")
    _edit(actor, item, changes, "dataset")
    return _dataset_out(actor, item, fields=True)


@router.put("/fields/{item_id}")
def update_field(item_id: str, body: FieldIn, request: Request, actor: Actor = Depends(current)):
    changes = body.model_dump(exclude_unset=True)
    _editor(actor, governance=set(changes) <= {"sensitivity"})
    item = find(actor.db, FieldRow, item_id)
    _visible_dataset(actor, item.dataset_id)
    check_version(request, item)
    _edit(actor, item, changes, "field")
    return {"id": item.id, "row_version": item.row_version, "manual": item.manual}


@router.post("/joins", status_code=201)
def create_join(body: JoinIn, actor: Actor = Depends(require("glossary.edit"))):
    left, right = _visible_dataset(actor, body.left_dataset_id), _visible_dataset(actor, body.right_dataset_id)
    if left.connection_id != right.connection_id:
        raise Invalid("Joins work within one source. Joining across sources is planned for phase 2.")
    if left.id == right.id:
        raise Invalid("Choose two different datasets")
    if body.cardinality not in ("many_to_one", "one_to_one", "one_to_many"):
        raise Invalid("Choose how the rows relate", field="cardinality")
    for first, second in body.keys:
        if not any(f.path == first for f in left.fields) or not any(f.path == second for f in right.fields):
            raise Invalid("A join key does not exist", field="keys")
    item = DatasetJoin(left_dataset_id=left.id, right_dataset_id=right.id, keys=[list(k) for k in body.keys], cardinality=body.cardinality)
    actor.db.add(item)
    actor.db.flush()
    actor.audit("join.create", object_type="join", object_id=item.id, object_name=f"{left.label} to {right.label}", detail={"keys": item.keys, "cardinality": item.cardinality})
    return {"id": item.id}


@router.delete("/joins/{item_id}", status_code=204)
def delete_join(item_id: str, actor: Actor = Depends(require("glossary.edit"))):
    item = find(actor.db, DatasetJoin, item_id)
    actor.audit("join.delete", object_type="join", object_id=item.id, detail={"keys": item.keys})
    actor.db.delete(item)
