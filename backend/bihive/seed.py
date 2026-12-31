"""Prepares the database: migrations, roles, and (locally) sample people, sources, definitions and dashboards.

`python -m bihive.seed` runs migrations and roles only when sample data is switched off, so the same
command prepares a production database.
"""

import logging
import random
from datetime import UTC, datetime, timedelta
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

from .ai.embeddings import embed
from .config import get_settings
from .db import new_id, session_scope, utcnow
from .engine.resolve import Catalog
from .models import (
    AccessPolicy,
    AiCall,
    Connection,
    DashboardShare,
    Dataset,
    DatasetJoin,
    Favourite,
    Field,
    GlossaryTerm,
    GroupMember,
    Indicator,
    IndicatorTarget,
    Role,
    TermMapping,
    UserAccount,
    UserGroup,
    UserRole,
)
from .security.rbac import ADMIN, AUDITOR, AUTHOR, ROLES, STEWARD, VIEWER
from .services.content import create_board, publish
from .services.definitions import slugify
from .services.generate import place, tile
from .services.sources import profile_dataset, select_datasets

log = logging.getLogger("bihive.seed")

PEOPLE = [
    # name, job title, role, attributes
    ("Daniel Reed", "Operations analyst", AUTHOR, {}),
    ("Priya Nair", "Data governance lead", STEWARD, {}),
    ("Leo Hartmann", "Quality data steward", STEWARD, {}),
    ("Grace Lin", "Chief operating officer", VIEWER, {}),
    ("Maya Torres", "Plant B manager", VIEWER, {"plant": ["Plant B"]}),
    ("Sam Okafor", "BI platform manager", ADMIN, {}),
    ("Elena Petrov", "Internal auditor", AUDITOR, {}),
]

OUTPUT = "manufacturing.production.daily_output"
PLANTS = "manufacturing.reference.plants"
SALES = "commercial.sales.monthly_sales"
STOCK = "supply.inventory.monthly_stock"
WARRANTY = "service.warranty_monthly"
CLAIMS = "service.warranty_claims"
RECEIVABLES = "finance.receivables"

DATASETS = {
    OUTPUT: ("Daily output", "Units, hours and waste for each plant, line and shift", "Operations"),
    PLANTS: ("Plants", "Plants with region and country", "Operations"),
    SALES: ("Monthly sales", "Net sales, plan and order fulfilment by region, channel and product", "Sales"),
    STOCK: ("Monthly stock", "Month-end stock, usage and purchasing by part group", "Supply chain"),
    WARRANTY: ("Warranty by month", "Claims, cost, units in warranty and reserve", "Quality"),
    CLAIMS: ("Warranty claims", "One row for each claim, with reason and status", "Quality"),
    RECEIVABLES: ("Receivables", "Open and overdue balance by region and channel", "Finance"),
}

MEASURES = [
    # name, dataset, field, aggregation, unit, domain, definition, synonyms
    ("Good units", OUTPUT, "good_units", "sum", "number", "Production", "Finished units that passed all checks.", ["output", "production", "units produced"]),
    ("Scrapped units", OUTPUT, "scrapped_units", "sum", "number", "Quality", "Units rejected in production that cannot be repaired.", ["scrap", "rejects"]),
    ("First pass units", OUTPUT, "first_pass_units", "sum", "number", "Quality", "Units that passed all checks the first time, without rework.", ["right first time"]),
    ("Units started", OUTPUT, "units_started", "sum", "number", "Production", "Units that entered the line.", ["started units"]),
    ("Planned hours", OUTPUT, "planned_hours", "sum", "hours", "Production", "Hours the line was scheduled to run.", ["scheduled hours"]),
    ("Run hours", OUTPUT, "run_hours", "sum", "hours", "Production", "Hours the line actually ran.", ["operating hours"]),
    ("Downtime hours", OUTPUT, "downtime_hours", "sum", "hours", "Production", "Hours the line stopped without a plan. Changeovers are not included.", ["downtime", "stoppage", "unplanned stops"]),
    ("Theoretical units", OUTPUT, "theoretical_units", "sum", "number", "Production", "Units the line would make at full rated speed in its run hours.", ["rated output"]),
    ("Waste tons", OUTPUT, "waste_tons", "sum", "number", "Sustainability", "Tons of production waste sent off site.", ["waste"]),
    ("Net sales", SALES, "net_sales", "sum", "currency", "Sales", "Invoiced sales less returns and discounts.", ["sales", "revenue", "turnover"]),
    ("Planned net sales", SALES, "planned_net_sales", "sum", "currency", "Sales", "Net sales in the approved annual plan.", ["sales plan", "budget"]),
    ("Order lines due", SALES, "order_lines_due", "sum", "number", "Supply chain", "Order lines promised for delivery in the period.", ["lines due"]),
    ("Order lines on time in full", SALES, "order_lines_on_time_in_full", "sum", "number", "Supply chain", "Order lines delivered complete by the promised date.", ["on-time lines"]),
    ("Inventory value", STOCK, "inventory_value", "avg_over_time", "currency", "Supply chain", "Value of stock at month end. Several months show their average, never their sum.", ["stock value", "inventory"]),
    ("Cost of goods sold", STOCK, "cost_of_goods_sold", "sum", "currency", "Supply chain", "Direct cost of the goods sold in the period.", ["cogs"]),
    ("Critical stock units", STOCK, "critical_stock_units", "avg_over_time", "number", "Supply chain", "Units of critical parts in stock at month end.", ["critical stock"]),
    ("Daily usage units", STOCK, "daily_usage_units", "avg_over_time", "number", "Supply chain", "Average units of critical parts used each day.", ["daily usage"]),
    ("Total spend", STOCK, "total_spend", "sum", "currency", "Supply chain", "Purchasing spend with all suppliers.", ["spend", "purchasing"]),
    ("Largest supplier spend", STOCK, "largest_supplier_spend", "sum", "currency", "Supply chain", "Spend with the largest supplier of each part group.", ["top supplier spend"]),
    ("Warranty claims", WARRANTY, "claims.count", "sum", "number", "Quality", "Warranty claims received in the period.", ["claims"]),
    ("Warranty cost", WARRANTY, "claims.cost", "sum", "currency", "Finance", "Cost of accepted warranty claims.", ["claim cost"]),
    ("Units in warranty", WARRANTY, "exposure.units_in_warranty", "avg_over_time", "number", "Quality", "Units sold that are still covered. Several months show their average.", ["covered units"]),
    ("Warranty reserve", WARRANTY, "exposure.reserve", "sum", "currency", "Finance", "Amount set aside for warranty claims in the period.", ["reserve"]),
    ("Claims handled", CLAIMS, "claim_number", "count", "number", "Quality", "Number of individual claims by claim date.", ["claim count"]),
    ("Receivables balance", RECEIVABLES, "balance.total", "avg_over_time", "currency", "Finance", "Open customer balance at month end.", ["receivables", "accounts receivable"]),
    ("Overdue balance", RECEIVABLES, "balance.overdue", "avg_over_time", "currency", "Finance", "Customer balance past the agreed payment term at month end.", ["overdue", "late payments"]),
]  # fmt: skip

DIMENSIONS = [
    # name, fields (preferred first), domain, definition, synonyms, parent
    ("Region", [(PLANTS, "region"), (SALES, "region"), (WARRANTY, "region"), (CLAIMS, "region"), (RECEIVABLES, "region")], "Operations", "Sales and production region.", ["area"], None),
    ("Country", [(PLANTS, "country")], "Operations", "Country of the plant.", [], "region"),
    ("Plant", [(OUTPUT, "plant"), (PLANTS, "plant"), (STOCK, "plant"), (CLAIMS, "plant")], "Operations", "Manufacturing site.", ["site", "factory", "plants"], "country"),
    ("Production line", [(OUTPUT, "line")], "Production", "Assembly line in a plant.", ["line"], "plant"),
    ("Shift", [(OUTPUT, "shift")], "Production", "Day or night shift.", [], "production_line"),
    ("Product line", [(OUTPUT, "product_line"), (SALES, "product_line"), (WARRANTY, "product.line"), (CLAIMS, "product.line")], "Product", "Group of products: water heating, heating or cooling.", ["product", "products"], None),
    ("Product model", [(CLAIMS, "product.model")], "Product", "Model code of the product.", ["model"], "product_line"),
    ("Channel", [(SALES, "channel"), (RECEIVABLES, "channel")], "Sales", "Route to the customer.", ["sales channel"], None),
    ("Part group", [(STOCK, "part_group")], "Supply chain", "Group of purchased parts.", ["parts", "component"], None),
    ("Claim reason", [(CLAIMS, "reason")], "Quality", "Fault reported by the customer.", ["fault", "reason"], None),
    ("Claim status", [(CLAIMS, "status")], "Quality", "Open, closed or rejected.", [], None),
    ("Supervisor", [(OUTPUT, "supervisor_name")], "Production", "Person in charge of the shift. Personal data, masked by default.", [], None),
]  # fmt: skip

KPIS = [
    # name, domain, formula, unit, direction, target, critical, breakdowns, description
    ("Overall equipment effectiveness", "Production", "({run_hours} / {planned_hours}) * ({units_started} / {theoretical_units}) * ({good_units} / {units_started})", "percent", "higher", 0.70, 0.66, ["plant", "production_line", "shift"], "Availability × performance × quality. Shows how much of the planned time makes good units at full speed."),
    ("First pass yield", "Quality", "{first_pass_units} / {units_started}", "percent", "higher", 0.97, 0.96, ["plant", "production_line", "product_line"], "Share of units that are right the first time."),
    ("Scrap rate", "Quality", "{scrapped_units} / ({good_units} + {scrapped_units})", "percent", "lower", 0.021, 0.03, ["plant", "production_line", "product_line"], "Share of finished units that are rejected."),
    ("On-time in full", "Supply chain", "{order_lines_on_time_in_full} / {order_lines_due}", "percent", "higher", 0.92, 0.88, ["region", "channel", "product_line"], "Share of order lines delivered complete by the promised date."),
    ("Inventory turns", "Supply chain", "{cost_of_goods_sold} / {inventory_value}", "ratio", "higher", 0.55, 0.50, ["plant", "part_group"], "How often stock is replaced in a month. 0.55 a month is about 6.6 a year."),
    ("Warranty claim rate", "Quality", "{warranty_claims} / {units_in_warranty}", "percent", "lower", 0.0017, 0.0020, ["product_line", "region"], "Claims in a month for each unit in warranty."),
    ("Sales against plan", "Sales", "{net_sales} / {planned_net_sales}", "percent", "higher", 1.0, 0.95, ["region", "channel", "product_line"], "Net sales as a share of the plan. 100% means the plan was met."),
    ("Waste intensity", "Sustainability", "{waste_tons} / {good_units}", "ratio", "lower", 0.0021, 0.0023, ["plant", "product_line"], "Tons of waste for each unit produced."),
]  # fmt: skip

KRIS = [
    # name, domain, formula, unit, direction, early warning, critical, breakdowns, description, category, appetite
    ("Unplanned downtime hours", "Production", "{downtime_hours}", "hours", "lower", 60, 80, ["plant", "production_line", "shift"], "Hours lost to unplanned stops in a month.", "Operational", "Short stops are expected. Stops that put weekly output at risk are not accepted."),
    ("Supplier concentration", "Supply chain", "{largest_supplier_spend} / {total_spend}", "percent", "lower", 0.45, 0.60, ["part_group", "plant"], "Share of spend with the largest supplier of a part group.", "Supply", "No part group should depend on one supplier for most of its spend."),
    ("Days of critical part stock", "Supply chain", "{critical_stock_units} / {daily_usage_units}", "days", "higher", 18, 14, ["part_group", "plant"], "Days that critical parts would last at the current usage.", "Supply", "Stock should cover the replenishment lead time of 14 days."),
    ("Warranty cost against reserve", "Finance", "{warranty_cost} / {warranty_reserve}", "percent", "lower", 0.90, 1.0, ["product_line", "region"], "Warranty cost as a share of the amount reserved.", "Financial", "Cost should stay inside the reserve in every quarter."),
    ("Overdue receivables", "Finance", "{overdue_balance} / {receivables_balance}", "percent", "lower", 0.10, 0.12, ["region", "channel"], "Share of customer balances past the agreed term.", "Financial", "Up to a tenth of balances may be late."),
]  # fmt: skip


def migrate() -> None:
    from alembic import command
    from alembic.config import Config

    command.upgrade(Config(str(Path(__file__).resolve().parents[1] / "alembic.ini")), "head")


def seed_roles(db: Session) -> None:
    known = set(db.scalars(select(Role.name)))
    db.add_all(Role(name=name, description=text) for name, text in ROLES.items() if name not in known)
    db.flush()


def prepare_local() -> None:
    migrate()
    with session_scope() as db:
        seed_roles(db)
        if get_settings().sample_data and not db.scalar(select(UserAccount.id).limit(1)):
            log.info("Adding sample people, sources, definitions and dashboards")
            seed_sample(db)
        if get_settings().sample_data:
            seed_token_history(db)


def seed_sample(db: Session) -> None:
    people = _people(db)
    owner, steward, second = people["Daniel Reed"], people["Priya Nair"], people["Leo Hartmann"]
    datasets = _sources(db, people["Sam Okafor"])
    _terms(db, datasets, steward, second)
    _indicators(db, people)
    db.flush()
    _policies(db, datasets, people)
    _dashboards(db, owner, people)


def _people(db: Session) -> dict[str, UserAccount]:
    found, start = {}, utcnow()
    for index, (name, title, role, attributes) in enumerate(PEOPLE):
        email = name.lower().replace(" ", ".") + "@example.com"
        # The sign-in list keeps this order.
        user = UserAccount(email=email, display_name=name, job_title=title, attributes=attributes, created_at=start + timedelta(milliseconds=index))
        user.roles.append(UserRole(role_name=role))
        db.add(user)
        found[name] = user
    db.flush()
    return found


def _sources(db: Session, admin: UserAccount) -> dict[str, Dataset]:
    sources = (("Sample lakehouse", "sample_lakehouse", [OUTPUT, PLANTS, SALES, STOCK]), ("Sample operations", "sample_operations", [WARRANTY, CLAIMS, RECEIVABLES]))
    found = {}
    for name, connector, paths in sources:
        connection = Connection(name=name, connector=connector, owner_id=admin.id, status="active", checked_at=utcnow(), last_sync_at=utcnow())
        db.add(connection)
        db.flush()
        for dataset in select_datasets(db, connection, paths)["added"]:
            label, description, _ = DATASETS[dataset.path]
            dataset.label, dataset.description = label, description
            dataset.manual = ["label", "description"]
            profile_dataset(db, dataset)
            found[dataset.path] = dataset
    output = found[OUTPUT]
    db.add(DatasetJoin(left_dataset_id=output.id, right_dataset_id=found[PLANTS].id, keys=[["plant", "plant"]], cardinality="many_to_one"))
    db.flush()
    return found


def _field(datasets: dict[str, Dataset], path: str, name: str) -> Field:
    return next(f for f in datasets[path].fields if f.path == name)


def _terms(db: Session, datasets: dict, author: UserAccount, approver: UserAccount) -> None:
    def add(name, kind, domain, definition, synonyms, fields, **extra):
        term = GlossaryTerm(
            key=new_id(), slug=slugify(name), name=name, kind=kind, definition=definition, domain=domain, synonyms=synonyms,
            state="approved", owner_id=author.id, created_by=author.id, edited_by=author.id, approved_by=approver.id, approved_at=utcnow(),
            embedding=embed(" ".join([name, *synonyms, definition])), **extra,
        )  # fmt: skip
        term.mappings.extend(TermMapping(field_id=_field(datasets, p, f).id, preferred=i == 0) for i, (p, f) in enumerate(fields))
        db.add(term)

    for name, path, field_name, aggregation, unit, domain, definition, synonyms in MEASURES:
        add(name, "measure", domain, definition, synonyms, [(path, field_name)], aggregation=aggregation, unit=unit)
    for name, fields, domain, definition, synonyms, parent in DIMENSIONS:
        add(name, "dimension", domain, definition, synonyms, fields, parent_slug=parent)
    # Two drafts show the review flow.
    draft = GlossaryTerm(
        key=new_id(), slug="rework_units", name="Rework units", kind="measure", aggregation="sum", unit="number", domain="Quality",
        definition="Units that failed a check, were repaired and then passed.", synonyms=["repaired units"], state="draft",
        owner_id=approver.id, created_by=approver.id, edited_by=approver.id, embedding=embed("Rework units repaired units"),
    )  # fmt: skip
    db.add(draft)
    db.flush()


def _indicators(db: Session, people: dict[str, UserAccount]) -> None:
    author, steward, contact = people["Daniel Reed"], people["Priya Nair"], people["Grace Lin"]

    def add(kind, name, domain, text, unit, direction, target, critical, breakdowns, description, **extra):
        item = Indicator(
            key=new_id(), slug=slugify(name), kind=kind, name=name, domain=domain, formula=text, unit=unit, direction=direction,
            grain="month", breakdowns=breakdowns, description=description, state="approved", owner_id=author.id, created_by=author.id,
            edited_by=author.id, approved_by=steward.id, approved_at=utcnow(), **extra,
        )  # fmt: skip
        item.targets.append(IndicatorTarget(target=target, critical=critical))
        db.add(item)
        return item

    for name, domain, text, unit, direction, target, critical, breakdowns, description in KPIS:
        add("KPI", name, domain, text, unit, direction, target, critical, breakdowns, description)
    links = {"Unplanned downtime hours": ["overall_equipment_effectiveness"], "Days of critical part stock": ["on_time_in_full"]}
    for name, domain, text, unit, direction, target, critical, breakdowns, description, category, appetite in KRIS:
        add(
            "KRI", name, domain, text, unit, direction, target, critical, breakdowns, description, risk_category=category,
            risk_appetite=appetite, escalation_contact_id=contact.id, linked_kpis=links.get(name, []),
        )  # fmt: skip


def _policies(db: Session, datasets: dict, people: dict[str, UserAccount]) -> None:
    group = UserGroup(name="Plant managers", description="See data for their own plant only")
    db.add(group)
    db.flush()
    db.add(GroupMember(group_id=group.id, user_id=people["Maya Torres"].id))
    db.add(
        AccessPolicy(
            name="Plant managers see their own plant", kind="row", subject_type="group", subject_id=group.id,
            dataset_ids=[datasets[p].id for p in (OUTPUT, PLANTS, STOCK, CLAIMS)],
            condition={"term": "plant", "op": "in", "attribute": "plant"},
        )
    )  # fmt: skip
    db.flush()


def _i(slug: str) -> list[dict]:
    return [{"indicator": slug}]


def _t(slug: str) -> list[dict]:
    return [{"term": slug}]


def _dashboards(db: Session, owner: UserAccount, people: dict[str, UserAccount]) -> None:
    catalog = Catalog(db)
    year = {"last": 12, "unit": "month"}
    plant = place([
        tile("Overall equipment effectiveness", "card", _i("overall_equipment_effectiveness"), w=3, h=2),
        tile("Scrap rate", "card", _i("scrap_rate"), w=3, h=2),
        tile("First pass yield", "card", _i("first_pass_yield"), w=3, h=2),
        tile("Unplanned downtime hours", "card", _i("unplanned_downtime_hours"), w=3, h=2),
        tile("Scrap rate by month", "line", _i("scrap_rate"), ["month"], w=7),
        tile("Scrap rate by plant", "bar", _i("scrap_rate"), ["plant"], w=5),
        tile("Downtime by month and plant", "stacked_bar", _t("downtime_hours"), ["month", "plant"], w=7),
        tile("OEE by plant and line", "heatmap", _i("overall_equipment_effectiveness"), ["plant", "production_line"], w=5),
        tile("Plant results", "table", [*_i("overall_equipment_effectiveness"), *_i("first_pass_yield"), *_i("scrap_rate"), *_t("good_units"), *_t("downtime_hours")], ["plant"], w=12),
    ])  # fmt: skip
    orders = place([
        tile("On-time in full", "card", _i("on_time_in_full"), w=3, h=2),
        tile("Sales against plan", "card", _i("sales_against_plan"), w=3, h=2),
        tile("Inventory turns", "card", _i("inventory_turns"), w=3, h=2),
        tile("Days of critical part stock", "card", _i("days_of_critical_part_stock"), w=3, h=2),
        tile("On-time in full by month", "line", _i("on_time_in_full"), ["month"], w=7),
        tile("On-time in full by region", "bar", _i("on_time_in_full"), ["region"], w=5),
        tile("Net sales by channel", "area", _t("net_sales"), ["month", "channel"], w=7),
        tile("Days of stock by part group", "bar", _i("days_of_critical_part_stock"), ["part_group"], w=5),
    ])  # fmt: skip
    risk = place([
        tile("Warranty claim rate", "card", _i("warranty_claim_rate"), w=3, h=2),
        tile("Warranty cost against reserve", "card", _i("warranty_cost_against_reserve"), w=3, h=2),
        tile("Overdue receivables", "card", _i("overdue_receivables"), w=3, h=2),
        tile("Supplier concentration", "card", _i("supplier_concentration"), w=3, h=2),
        tile("Warranty cost and reserve", "line", [*_t("warranty_cost"), *_t("warranty_reserve")], ["month"], w=7),
        tile("Claims by reason", "bar", _t("claims_handled"), ["claim_reason"], w=5),
        tile("Overdue receivables by month and region", "line", _i("overdue_receivables"), ["month", "region"], w=7),
        tile("Supplier concentration by part group", "bar", _i("supplier_concentration"), ["part_group"], w=5),
    ])  # fmt: skip
    boards = (
        ("Plant performance", "Output, quality and downtime for every plant", "Production", plant, ["plant", "production_line", "product_line", "region"]),
        ("Order fulfilment", "Deliveries, sales and stock against target", "Supply chain", orders, ["region", "channel", "product_line", "part_group"]),
        ("Warranty and risk", "Early signs of quality, supply and credit risk", "Risk", risk, ["region", "product_line", "part_group"]),
    )  # fmt: skip
    for name, description, domain, tiles, terms in boards:
        for item in tiles:
            for slug in item["plan"]["dimensions"]:
                catalog.label(slug)
        filters = {"terms": terms, "defaults": {}, "period": year}
        board = create_board(db, owner, name, tiles, domain=domain, description=description, filters=filters)
        board.created_by = owner.id
        publish(db, board)
        db.add(DashboardShare(dashboard_id=board.id, subject_type="everyone", subject_id=""))
        if name == "Plant performance":
            for person in ("Daniel Reed", "Grace Lin", "Maya Torres"):
                db.add(Favourite(user_id=people[person].id, dashboard_id=board.id))


def seed_token_history(db: Session) -> None:
    """Adds sample model usage when the workspace has no recorded tokens yet.

    Built-in rules do not use tokens, so a fresh sample workspace would otherwise have an empty trend.
    """
    if db.scalar(select(AiCall.id).where(AiCall.tokens_in + AiCall.tokens_out > 0).limit(1)):
        return
    people = list(db.scalars(select(UserAccount).where(UserAccount.email != "elena.petrov@example.com")))
    if not people:
        return
    rng = random.Random(7)
    features = [("aura", 900, 280), ("insights", 1400, 420), ("recommendations", 700, 180), ("instructions", 600, 160), ("adhoc", 800, 240), ("definitions", 500, 120)]
    models = [("gpt-4.1-mini", 0.4), ("gpt-4.1", 1.0)]
    now = datetime.now(UTC).replace(minute=0, second=0, microsecond=0)
    for day in range(89, -1, -1):
        when = now - timedelta(days=day)
        calls = 3 + (day % 5) + (2 if when.weekday() < 5 else 0)
        for _ in range(calls):
            person = rng.choice(people)
            feature, base_in, base_out = rng.choice(features)
            model, weight = rng.choice(models)
            growth = 1 + (89 - day) / 180
            tokens_in = int(base_in * weight * growth * rng.uniform(0.75, 1.25))
            tokens_out = int(base_out * weight * growth * rng.uniform(0.7, 1.3))
            outcome = "success" if rng.random() > 0.08 else rng.choice(["invalid answer 1", "error"])
            if outcome != "success":
                tokens_out = int(tokens_out * 0.2)
            cost = (tokens_in * 2.5 + tokens_out * 10.0) / 1e6
            db.add(AiCall(
                at=when.replace(hour=rng.randint(7, 18), minute=rng.randint(0, 59)),
                user_id=person.id, user_name=person.email, feature=feature, model=model, prompt_version="sample",
                tokens_in=tokens_in, tokens_out=tokens_out, cost_usd=round(cost, 6), duration_ms=rng.randint(400, 2800),
                outcome=outcome, correlation_id=new_id(),
            ))
    db.flush()
    log.info("Added sample token usage for the home dashboard")


def main() -> None:
    logging.basicConfig(level=logging.INFO)
    if get_settings().environment == "production":
        migrate()
        with session_scope() as db:
            seed_roles(db)
    else:
        prepare_local()


if __name__ == "__main__":
    main()
