"""Runs the saved query plans of an export and hands the results to a format writer."""

import re
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from sqlalchemy.orm import Session

from ..db import utcnow
from ..engine.execute import QueryContext, run_card, run_plan
from ..engine.plan import QueryPlan
from ..errors import AppError, Forbidden, Invalid
from ..models import ExportJob, UserAccount
from ..security.rbac import permissions_for
from ..services.settings import all_settings

FORMATS = ("pdf", "pptx", "xlsx", "csv")
_ORDER = ["public", "internal", "personal", "restricted"]


@dataclass
class ExportTile:
    title: str
    chart: str
    options: dict
    result: dict | None = None
    error: str = ""


@dataclass
class ExportData:
    title: str
    user_name: str
    created: str
    label: str
    currency: str
    paper: str
    filters: list[str]
    tiles: list[ExportTile] = field(default_factory=list)
    summary: list[str] = field(default_factory=list)
    summary_engine: str = ""
    truncated: bool = False

    @property
    def footer(self) -> str:
        return f"{self.label} · {self.user_name} · {self.created}"

    def definitions(self) -> list[dict]:
        found = {}
        for item in self.tiles:
            for definition in (item.result or {}).get("meta", {}).get("definitions", []):
                found[(definition["slug"], definition["version"])] = definition
        return list(found.values())

    def as_of(self) -> str:
        times = [t.result["meta"]["as_of"] for t in self.tiles if t.result and t.result["meta"]["as_of"]]
        return min(times) if times else ""


def ensure_can_export(settings: dict, roles: set[str]) -> None:
    if "exports.create" not in permissions_for(roles) or not roles & set(settings["export_roles"]):
        raise Forbidden("Exporting is switched off for your role")


def pin_versions(tiles: list[dict], ctx: QueryContext) -> list[dict]:
    """Stores the definition versions on screen, so a later change does not alter the file."""
    pinned = []
    for item in tiles:
        plan = item.get("plan")
        if plan:
            plan = QueryPlan.model_validate(plan).model_dump(mode="json", exclude_none=True)
            for m in plan["measures"]:
                if m.get("indicator") and not m.get("version"):
                    m["version"] = ctx.catalog.indicator(m["indicator"]).version
        pinned.append({"title": str(item["title"])[:300], "chart": item["chart"], "plan": plan, "options": item.get("options") or {}})
    return pinned


def collect(db: Session, job: ExportJob, user: UserAccount) -> ExportData:
    settings, snapshot = all_settings(db), job.snapshot
    ensure_can_export(settings, {r.role_name for r in user.roles})
    ctx = QueryContext(db, user, purpose="export")
    limit = {"xlsx": settings["excel_row_limit"], "csv": settings["csv_row_limit"]}.get(job.format)
    zone = ZoneInfo(settings["timezone"])
    data = ExportData(
        title=job.title, user_name=user.display_name,
        created=utcnow().astimezone(zone).strftime("%d %b %Y, %H:%M %Z"), label="Internal",
        currency=snapshot.get("currency", "USD"), paper=snapshot.get("paper", "Letter"),
        filters=snapshot.get("filters", []), summary=snapshot.get("summary", []), summary_engine=snapshot.get("summary_engine", ""),
    )  # fmt: skip
    sensitivity = "public"
    for item in snapshot["tiles"]:
        exported = ExportTile(item["title"], item["chart"], item["options"])
        data.tiles.append(exported)
        if not item["plan"]:
            continue
        plan = QueryPlan.model_validate(item["plan"])
        try:
            if item["chart"] == "card":
                exported.result = run_card(ctx, plan)
            else:
                # A chosen "top 15" is kept. Otherwise data files hold the full filtered result.
                full = limit if limit and plan.limit >= 1000 else None
                exported.result = run_plan(ctx, plan, row_limit=full)
        except AppError as error:
            exported.error = error.detail
            continue
        meta = exported.result["meta"]
        dataset = ctx.catalog.datasets[meta["dataset_id"]]
        if not dataset.export_allowed:
            raise Forbidden(f"Exporting is switched off for {dataset.label}")
        data.truncated |= meta["truncated"] and plan.limit >= 1000
        sensitivity = max(sensitivity, meta["sensitivity"], key=_ORDER.index)
    data.label = sensitivity.capitalize()
    if not any(t.result or t.chart == "text" for t in data.tiles):
        raise Invalid(next((t.error for t in data.tiles if t.error), "There is nothing to export"))
    return data


def file_name(data: ExportData, form: str) -> str:
    """The label, user and time are in the name, because a CSV file has nowhere else to carry them."""

    def clean(text):
        return re.sub(r"[^A-Za-z0-9]+", "-", text).strip("-")[:60]

    stamp = datetime.now().strftime("%Y%m%d-%H%M")
    parts = [clean(data.title), clean(data.label), clean(data.user_name), stamp]
    if data.truncated:
        parts.append("ROW-LIMIT-REACHED")
    return "_".join(parts) + f".{form}"


def write(data: ExportData, form: str, target: Path) -> None:
    if form == "csv":
        from .csvfile import write_csv as writer
    elif form == "xlsx":
        from .excel import write_xlsx as writer
    elif form == "pptx":
        from .powerpoint import write_pptx as writer
    elif form == "pdf":
        from .pdf import write_pdf as writer
    else:
        raise Invalid("Choose PDF, PowerPoint, Excel or CSV")
    writer(data, target)


def safe_text(value) -> str:
    """Stops spreadsheet programs from running text as a formula."""
    text = str(value)
    return "'" + text if text[:1] in ("=", "+", "-", "@", "\t", "\r") else text


def card_rows(result: dict) -> tuple[list[dict], list[dict]]:
    """A card as a one-row table, with the value shown on screen."""
    column = next(c for c in result["columns"] if c["role"] == "measure")
    card = result["card"]
    words = {"on_target": "On target", "watch": "Watch", "critical": "Critical", "none": "No target"}
    columns = [column, {**column, "key": "target", "label": "Target"}, {"key": "status", "label": "Status", "role": "dimension", "type": "string"},
               {"key": "basis", "label": "Basis", "role": "dimension", "type": "string"}]  # fmt: skip
    return columns, [{column["key"]: card["value"], "target": card.get("target"), "status": words[card["status"]], "basis": card["basis"]}]


def table_of(item: ExportTile) -> tuple[list[dict], list[dict]]:
    return card_rows(item.result) if "card" in item.result else (item.result["columns"], item.result["rows"])


def pivot(result: dict) -> tuple[list, list, dict]:
    """Splits rows into categories and series. Returns (categories, series names, values by pair)."""
    dims = [c for c in result["columns"] if c["role"] != "measure"]
    measures = [c for c in result["columns"] if c["role"] == "measure"]
    categories, series, values = {}, {}, {}
    for row in result["rows"]:
        category = row[dims[0]["key"]] if dims else ""
        categories[category] = True
        if len(dims) > 1:
            name = row[dims[1]["key"]]
            series[name] = True
            values[(category, name)] = row[measures[0]["key"]]
        else:
            for m in measures:
                series[m["label"]] = True
                values[(category, m["label"])] = row[m["key"]]
    return list(categories), list(series), values
