"""Numbers, access rules and the promise that one plan gives one answer on every source."""

from datetime import date, datetime

import mongomock
import pytest
from sqlalchemy import select

from bihive import sampledata
from bihive.connectors.base import Limits
from bihive.connectors.sample import SampleLakehouse, SampleOperations
from bihive.engine import formula
from bihive.engine.execute import QueryContext, run_plan
from bihive.engine.plan import Period, QueryPlan, period_bounds, period_start, previous_period
from bihive.engine.resolve import resolve
from bihive.errors import Invalid, PlanError
from bihive.models import Dataset, QueryLog, UserAccount

YEAR = {"last": 12, "unit": "month"}


def query(person, status=200, chart="table", **plan):
    return person.post("/queries", {"plan": plan, "chart": chart}, status=status)


# --- Formulas and periods ---------------------------------------------------


def evaluate(text, values):
    sql = formula.to_sql(formula.parse(text), lambda slug: str(values[slug]))
    import duckdb

    return duckdb.sql(f"SELECT {sql}").fetchall()[0][0]


def test_formula_order_of_operations_and_zero():
    values = {"a": 10.0, "b": 4.0, "c": 2.0}
    assert evaluate("{a} - {b} - {c}", values) == 4
    assert evaluate("{a} ÷ ({b} + {c}) × 3", values) == 5
    assert evaluate("{a} / ({b} - {b})", values) is None


@pytest.mark.parametrize("text", ["", "{a} {b}", "({a}", "{a} +", "{a}; DROP TABLE x", "3 + 4", "sum({a})", "{A}"])
def test_formula_refuses_anything_else(text):
    with pytest.raises(Invalid):
        formula.parse(text)


def test_results_that_grow_with_time_are_recognised():
    def grows(text, averaged=()):
        return formula.grows_with_period(formula.parse(text), set(averaged))

    assert grows("{hours}")
    assert grows("{cost} / {stock}", ["stock"])
    assert grows("{a} + {b}")
    assert not grows("{scrapped} / ({good} + {scrapped})")
    assert not grows("{overdue} / {balance}", ["overdue", "balance"])


def test_periods_follow_the_fiscal_calendar():
    day = date(2026, 12, 29)
    assert period_bounds(Period(last=3, unit="month"), day) == (date(2026, 10, 1), date(2027, 1, 1))
    assert period_start(day, "quarter", 2) == date(2026, 11, 1)
    assert period_start(day, "year", 4) == date(2026, 4, 1)
    assert period_start(date(2026, 1, 15), "year", 4) == date(2025, 4, 1)
    earlier = previous_period(Period(last=12, unit="month"), day)
    assert (earlier.start, earlier.end) == (date(2025, 1, 1), date(2025, 12, 31))


# --- Results against an independent calculation -----------------------------


def test_scrap_rate_equals_a_calculation_from_raw_rows(author):
    result = query(author, measures=[{"indicator": "scrap_rate"}], dimensions=["plant"], period=YEAR)
    start, end = (date.fromisoformat(result["meta"]["period"][k]) for k in ("start", "end"))
    rows = sampledata.production_rows(date.today())
    expected = {}
    for day, plant, good, scrapped in zip(rows["production_date"], rows["plant"], rows["good_units"], rows["scrapped_units"], strict=True):
        if start <= day < end:
            total = expected.setdefault(plant, [0, 0])
            total[0] += scrapped
            total[1] += good + scrapped
    assert {r["plant"]: r["scrap_rate"] for r in result["rows"]} == pytest.approx({p: s / t for p, (s, t) in expected.items()})


def test_stock_is_averaged_over_months_and_never_summed(author):
    result = query(author, measures=[{"term": "inventory_value"}], dimensions=["plant"], period=YEAR)
    start, end = (date.fromisoformat(result["meta"]["period"][k]) for k in ("start", "end"))
    rows = sampledata.stock_rows(date.today())
    months: dict = {}
    for month, plant, value in zip(rows["month"], rows["plant"], rows["inventory_value"], strict=True):
        if start <= month < end:
            months.setdefault(plant, {}).setdefault(month, 0)
            months[plant][month] += value
    expected = {p: sum(m.values()) / len(m) for p, m in months.items()}
    assert {r["plant"]: r["inventory_value"] for r in result["rows"]} == pytest.approx(expected)


def test_join_brings_region_to_daily_output(author):
    by_region = query(author, measures=[{"term": "good_units"}], dimensions=["region"], period=YEAR)["rows"]
    by_plant = {r["plant"]: r["good_units"] for r in query(author, measures=[{"term": "good_units"}], dimensions=["plant"], period=YEAR)["rows"]}
    totals = {r["region"]: r["good_units"] for r in by_region}
    assert totals["North America"] == by_plant["Plant A"] + by_plant["Plant B"]
    assert sum(totals.values()) == sum(by_plant.values())


PLANS = [
    {"measures": [{"indicator": "inventory_turns"}], "dimensions": ["month"], "period": YEAR},
    {"measures": [{"indicator": "supplier_concentration"}, {"term": "total_spend"}], "dimensions": ["plant", "part_group"], "period": YEAR},
    {"measures": [{"indicator": "days_of_critical_part_stock"}], "dimensions": ["quarter", "plant"], "period": {"last": 6, "unit": "quarter"}},
    {"measures": [{"term": "inventory_value"}], "filters": [{"term": "part_group", "op": "in", "value": ["Tanks", "Coils"]}], "period": YEAR},
    {"measures": [{"term": "total_spend"}], "dimensions": ["part_group"], "filters": [{"term": "plant", "op": "ne", "value": "Plant A"}], "sort": [{"by": "total_spend", "dir": "asc"}], "limit": 3},
    {"measures": [{"term": "cost_of_goods_sold"}], "dimensions": ["year"], "period": {"last": 3, "unit": "year"}},
    {"measures": [{"term": "total_spend"}], "dimensions": ["part_group"], "filters": [{"term": "part_group", "op": "contains", "value": "an"}], "period": YEAR},
    {"dimensions": ["part_group"]},
]


@pytest.mark.parametrize("plan", PLANS)
def test_both_compilers_give_the_same_answer(db, plan):
    """Connector contract: the same rows are loaded in DuckDB and MongoDB and the same plan runs on both."""
    ctx = QueryContext(db, db.scalar(select(UserAccount).where(UserAccount.display_name == "Daniel Reed")))
    resolved = resolve(QueryPlan.model_validate(plan), ctx.catalog, ctx.policy, today=ctx.today)
    sql = SampleLakehouse({}, "")
    from_sql = sql.execute(sql.compile(resolved, 1000), Limits(1000, 30)).rows

    rows = sampledata.stock_rows(date.today())
    names = list(rows)
    client = mongomock.MongoClient(tz_aware=True)
    documents = [dict(zip(names, values, strict=True)) for values in zip(*rows.values(), strict=True)]
    for document in documents:
        document["month"] = datetime(document["month"].year, document["month"].month, 1)
    client["supply"]["inventory.monthly_stock"].insert_many(documents)

    class Copy(SampleOperations):
        def _client(self):
            return client

    mongo = Copy({}, "")
    from_mongo = mongo.execute(mongo.compile(resolved, 1000), Limits(1000, 30)).rows
    assert len(from_sql) == len(from_mongo) > 0
    from bihive.engine.mongo import read_bucket

    grains = {d.key: d.grain for d in resolved.dimensions if d.grain}

    def tidy(found):
        result = []
        for row in found:
            clean = {}
            for key, value in row.items():
                if key in grains:
                    value = date.fromisoformat(value[:10]) if isinstance(value, str) and value.count("-") == 2 else value
                    value = read_bucket(value, grains[key], 1).isoformat()
                clean[key] = round(value, 6) if isinstance(value, float) else value
            result.append(clean)
        return sorted(result, key=lambda r: str(sorted(r.items())))

    left, right = tidy(from_sql), tidy(from_mongo)
    for a, b in zip(left, right, strict=True):
        assert a.keys() == b.keys()
        for key in a:
            assert a[key] == (pytest.approx(b[key]) if isinstance(b[key], float | int) else b[key]), key


def test_measures_from_different_datasets_are_not_mixed(author):
    answer = query(author, 422, measures=[{"term": "net_sales"}, {"term": "good_units"}])
    assert "different datasets" in answer["detail"]


def test_only_approved_terms_can_be_used(author):
    assert query(author, 422, measures=[{"term": "rework_units"}])["code"]
    assert query(author, 422, measures=[{"term": "good_units"}], dimensions=["plant; DROP TABLE x"])
    assert query(author, 422, measures=[{"term": "good_units", "sql": "1"}])


def test_filter_values_are_parameters(author):
    result = query(author, measures=[{"term": "good_units"}], filters=[{"term": "plant", "op": "eq", "value": "x' OR 1=1 --"}])
    assert result["rows"] == []
    assert "OR 1=1" not in result["meta"]["query"]["text"]


def test_dashboard_filters_that_do_not_fit_are_reported(author):
    result = query(author, measures=[{"term": "net_sales"}], filters=[{"term": "plant", "op": "in", "value": ["Plant A"], "optional": True}], period=YEAR)
    assert result["meta"]["excluded_filters"] == [{"term": "plant", "label": "Plant"}]


# --- Access rules -----------------------------------------------------------


def test_row_rules_limit_every_way_to_read_data(plant_viewer, viewer):
    limited = query(plant_viewer, measures=[{"term": "good_units"}], dimensions=["plant"], period=YEAR)
    assert [r["plant"] for r in limited["rows"]] == ["Plant B"]
    assert limited["meta"]["row_rules"] == ["Plant managers see their own plant"]
    assert len(query(viewer, measures=[{"term": "good_units"}], dimensions=["plant"], period=YEAR)["rows"]) == 4
    total = query(plant_viewer, chart="card", measures=[{"indicator": "scrap_rate"}], period=YEAR)["card"]["value"]
    assert total == pytest.approx(query(viewer, chart="card", measures=[{"indicator": "scrap_rate"}], filters=[{"term": "plant", "value": ["Plant B"]}], period=YEAR)["card"]["value"])
    assert plant_viewer.get("/filter-values?term=plant")["items"] == ["Plant B"]
    # The preferred field for region is on the joined plants table, which has the rule as well.
    assert [r["region"] for r in query(plant_viewer, measures=[{"term": "good_units"}], dimensions=["region"], period=YEAR)["rows"]] == ["North America"]
    rows = plant_viewer.post("/queries/rows", {"plan": {"measures": [{"term": "good_units"}], "period": {"last": 1, "unit": "month"}}})
    assert {r["plant"] for r in rows["rows"]} == {"Plant B"}


def test_asking_for_another_plant_gives_nothing(plant_viewer):
    assert query(plant_viewer, measures=[{"term": "good_units"}], filters=[{"term": "plant", "op": "eq", "value": "Plant A"}])["rows"] == []


def test_missing_attribute_never_opens_data(admin, plant_viewer):
    user = next(u for u in admin.get("/users")["items"] if u["display_name"] == "Maya Torres")
    body = {k: user[k] for k in ("email", "display_name", "job_title", "group_ids")} | {"roles": ["Viewer"]}
    saved = admin.put(f"/users/{user['id']}", {**body, "attributes": {}}, version=user["row_version"])
    assert query(plant_viewer, measures=[{"term": "good_units"}], dimensions=["plant"])["rows"] == []
    admin.put(f"/users/{user['id']}", {**body, "attributes": user["attributes"]}, version=saved["row_version"])


def test_personal_fields_are_masked_everywhere(author, admin):
    refused = query(author, 403, measures=[{"term": "good_units"}], dimensions=["supervisor"])
    assert refused["code"] == "no_data_access"
    author.get("/filter-values?term=supervisor", status=403)
    rows = author.post("/queries/rows", {"plan": {"measures": [{"term": "good_units"}], "period": {"last": 1, "unit": "month"}}})
    masked = {c["key"] for c in rows["columns"] if c["masked"]}
    assert masked == {"supervisor_name", "supervisor_email"}
    assert not masked & set(rows["rows"][0])

    dataset = next(d for d in admin.get("/datasets")["items"] if d["label"] == "Daily output")
    field = next(f for f in admin.get(f"/datasets/{dataset['id']}")["fields"] if f["path"] == "supervisor_name")
    assert field["profile"]["min"] is None
    policy = {"name": "Analyst may see supervisors", "kind": "unmask", "subject_type": "user", "subject_id": author.id, "field_ids": [field["id"]]}
    created = admin.post("/policies", policy, 201)
    assert query(author, measures=[{"term": "good_units"}], dimensions=["supervisor"])["rows"]
    admin.delete(f"/policies/{created['id']}")
    query(author, 403, measures=[{"term": "good_units"}], dimensions=["supervisor"])


def test_a_rule_that_cannot_be_applied_refuses_the_query(db):
    from bihive.engine.policy import EffectivePolicy, RowRule
    from bihive.errors import NoDataAccess

    ctx = QueryContext(db, db.scalar(select(UserAccount).where(UserAccount.display_name == "Daniel Reed")))
    sales = db.scalar(select(Dataset).where(Dataset.label == "Monthly sales"))
    ctx.policy = EffectivePolicy([RowRule("Shift rule", frozenset([sales.id]), "shift", "in", ("Day",))])
    with pytest.raises(NoDataAccess):
        run_plan(ctx, QueryPlan(measures=[{"term": "net_sales"}]))


def test_cache_is_not_shared_between_people_with_different_access(viewer, plant_viewer):
    plan = {"measures": [{"term": "scrapped_units"}], "dimensions": ["plant"], "period": YEAR}
    assert query(viewer, **plan)["meta"]["cached"] is False
    assert query(viewer, **plan)["meta"]["cached"] is True
    limited = query(plant_viewer, **plan)
    assert limited["meta"]["cached"] is False
    assert len(limited["rows"]) == 1


def test_queries_are_logged_without_values(author, db, auditor):
    query(author, measures=[{"term": "good_units"}], filters=[{"term": "plant", "op": "eq", "value": "Plant C"}])
    entry = db.scalar(select(QueryLog).order_by(QueryLog.at.desc()))
    assert entry.user_name == "daniel.reed@example.com"
    assert "Plant C" not in entry.statement
    assert entry.dataset_path == "manufacturing.production.daily_output"
    assert auditor.get("/logs/queries")["items"][0]["statement"] == entry.statement


def test_cards_judge_hours_for_one_month(author):
    card = query(author, chart="card", measures=[{"indicator": "unplanned_downtime_hours"}], period=YEAR)["card"]
    assert card["basis"].startswith("Average for each month")
    assert 20 < card["value"] < 80
    assert card["target"] == 60


def test_plan_errors_are_readable(db):
    ctx = QueryContext(db, db.scalar(select(UserAccount).where(UserAccount.display_name == "Daniel Reed")))
    with pytest.raises(PlanError, match="cannot be broken down by Channel"):
        run_plan(ctx, QueryPlan(measures=[{"term": "good_units"}], dimensions=["channel"]))
