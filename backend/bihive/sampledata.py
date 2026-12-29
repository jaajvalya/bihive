"""Invented manufacturing data for local use. It is not Rheem data.

Values are seeded by date, so a given day always has the same numbers whenever it is generated.
"""

import math
import random
from datetime import UTC, date, datetime, timedelta

from .engine.plan import month_shift

HISTORY_DAYS = 800
HISTORY_MONTHS = 26

PLANTS = {
    # name: (region, country, efficiency offset, scrap rate, downtime weight)
    "Plant A": ("North America", "United States", 0.012, 0.0222, 0.8),
    "Plant B": ("North America", "Mexico", -0.028, 0.0288, 1.7),
    "Plant C": ("Latin America", "Brazil", 0.004, 0.0212, 1.0),
    "Plant D": ("Asia Pacific", "Vietnam", 0.010, 0.0198, 0.6),
}
PRODUCTS = {"Line 1": "Water heating", "Line 2": "Cooling", "Line 3": "Heating"}
CHANNELS = {"Wholesale": 1.0, "Retail": 0.55, "E-commerce": 0.25}
REGION_SIZE = {"North America": 1.0, "Latin America": 0.35, "Asia Pacific": 0.45}
PART_GROUPS = {"Compressors": 1.6, "Burners": 0.9, "Tanks": 1.2, "Controls": 0.7, "Coils": 1.0}
SUPERVISORS = ["Avery Stone", "Jordan Lake", "Casey Brook", "Morgan Field", "Riley Marsh", "Quinn Dale"]


def _progress(day: date, today: date) -> float:
    return 1 - (today - day).days / HISTORY_DAYS


def production_rows(today: date) -> dict[str, list]:
    columns = (
        "production_date", "plant", "line", "product_line", "shift", "good_units", "scrapped_units",
        "first_pass_units", "units_started", "planned_hours", "run_hours", "downtime_hours",
        "theoretical_units", "waste_tons", "supervisor_name", "supervisor_email",
    )  # fmt: skip
    data: dict[str, list] = {name: [] for name in columns}
    for back in range(HISTORY_DAYS, 0, -1):
        day = today - timedelta(days=back)
        if day.weekday() == 6:
            continue
        progress = _progress(day, today)
        for plant_index, (plant, (_, _, efficiency, scrap, weight)) in enumerate(PLANTS.items()):
            for line_index, (line, product) in enumerate(PRODUCTS.items()):
                for shift_index, shift in enumerate(("Day", "Night")):
                    rng = random.Random(f"{day.toordinal()}-{plant}-{line}-{shift}")
                    downtime = round(rng.expovariate(1 / 3.2) * weight, 2) if rng.random() < 0.028 else 0.0
                    downtime = min(downtime, 7.0)
                    changeover = max(0.2, rng.gauss(1.28 - 0.35 * progress - 6 * efficiency, 0.25))
                    run = round(max(0.5, 8 - downtime - changeover), 2)
                    theoretical = round(run * 62)
                    pace = 0.845 + 0.025 * progress + efficiency + rng.gauss(0, 0.02) - 0.012 * shift_index
                    started = max(1, round(theoretical * min(pace, 0.99)))
                    drift = 0.004 * progress if plant == "Plant B" else -0.004 * progress
                    rate = max(0.004, rng.gauss(scrap + drift + 0.002 * shift_index, 0.004))
                    scrapped = round(started * rate)
                    reworked = round(started * max(0, rng.gauss(0.009, 0.003)))
                    supervisor = SUPERVISORS[(plant_index * 2 + line_index + shift_index) % len(SUPERVISORS)]
                    row = (
                        day, plant, line, product, shift, started - scrapped, scrapped,
                        started - scrapped - reworked, started, 8.0, run, downtime, theoretical,
                        round(started * rng.gauss(0.00215 - 0.0002 * progress, 0.0001), 4),
                        supervisor, supervisor.lower().replace(" ", ".") + "@example.com",
                    )  # fmt: skip
                    for name, value in zip(columns, row, strict=True):
                        data[name].append(value)
    return data


def plant_rows() -> dict[str, list]:
    return {
        "plant": list(PLANTS),
        "region": [p[0] for p in PLANTS.values()],
        "country": [p[1] for p in PLANTS.values()],
    }


def complete_months(today: date) -> list[date]:
    return [month_shift(today, -n) for n in range(HISTORY_MONTHS, 0, -1)]


def sales_rows(today: date) -> dict[str, list]:
    names = ("month", "region", "channel", "product_line", "net_sales", "planned_net_sales",
             "order_lines_due", "order_lines_on_time_in_full")  # fmt: skip
    data: dict[str, list] = {n: [] for n in names}
    for index, month in enumerate(complete_months(today)):
        for region, size in REGION_SIZE.items():
            for channel, share in CHANNELS.items():
                for product in PRODUCTS.values():
                    rng = random.Random(f"sales-{month}-{region}-{channel}-{product}")
                    phase = {"Water heating": 1, "Heating": 0, "Cooling": 6}[product]
                    season = 1 + 0.18 * math.cos((month.month - phase) / 12 * 2 * math.pi)
                    growth = 1 + (0.012 if channel == "E-commerce" else 0.003) * index
                    plan = 2_400_000 * size * share * season * growth
                    actual = plan * rng.gauss(0.985 if region != "Asia Pacific" else 1.03, 0.04)
                    due = max(20, round(actual / 5200))
                    rate = min(1, max(0.6, rng.gauss(0.925 - (0.04 if region == "Latin America" else 0), 0.02)))
                    row = (month, region, channel, product, round(actual, 2), round(plan, 2), due, round(due * rate))
                    for name, value in zip(names, row, strict=True):
                        data[name].append(value)
    return data


def stock_rows(today: date) -> dict[str, list]:
    names = ("month", "plant", "part_group", "inventory_value", "cost_of_goods_sold", "critical_stock_units",
             "daily_usage_units", "total_spend", "largest_supplier_spend")  # fmt: skip
    data: dict[str, list] = {n: [] for n in names}
    for index, month in enumerate(complete_months(today)):
        for plant in PLANTS:
            for group, size in PART_GROUPS.items():
                rng = random.Random(f"stock-{month}-{plant}-{group}")
                usage = 120 * size * rng.gauss(1, 0.06)
                days = max(3, rng.gauss(21 - (5 if group == "Compressors" else 0) - 0.12 * index, 2.2))
                spend = 410_000 * size * rng.gauss(1, 0.08)
                share = min(0.95, max(0.15, rng.gauss(0.58 if group == "Compressors" else 0.36, 0.03) + 0.002 * index))
                row = (month, plant, group, round(900_000 * size * rng.gauss(1, 0.05), 2),
                       round(505_000 * size * rng.gauss(1, 0.07), 2), round(usage * days), round(usage),
                       round(spend, 2), round(spend * share, 2))  # fmt: skip
                for name, value in zip(names, row, strict=True):
                    data[name].append(value)
    return data


def _moment(day: date) -> datetime:
    return datetime(day.year, day.month, day.day, tzinfo=UTC)


def warranty_monthly(today: date) -> list[dict]:
    documents = []
    for index, month in enumerate(complete_months(today)):
        for region, size in REGION_SIZE.items():
            for product in PRODUCTS.values():
                rng = random.Random(f"warranty-{month}-{region}-{product}")
                units = round(86_000 * size * (1 + 0.004 * index))
                rate = rng.gauss(0.0016 if product != "Cooling" else 0.0021, 0.00015)
                claims = max(1, round(units * rate))
                cost = claims * rng.gauss(212, 14)
                documents.append(
                    {
                        "month": _moment(month),
                        "region": region,
                        "product": {"line": product},
                        "claims": {"count": claims, "cost": round(cost, 2)},
                        "exposure": {
                            "units_in_warranty": units,
                            "reserve": round(units * 0.00175 * 212 * (1.18 if product != "Cooling" else 1.08), 2),
                        },
                    }
                )
    return documents


def warranty_claims(today: date) -> list[dict]:
    reasons = ["Leak", "Ignition fault", "Sensor fault", "Noise", "No heat", "Compressor fault"]
    documents = []
    for number in range(2400):
        rng = random.Random(f"claim-{number}")
        plant = rng.choices(list(PLANTS), weights=[3, 4, 2, 2])[0]
        product = rng.choice(list(PRODUCTS.values()))
        name = f"Customer {rng.randint(1000, 9999)}"
        documents.append(
            {
                "claim_number": f"C-{100000 + number}",
                "claim_date": _moment(today - timedelta(days=rng.randint(1, HISTORY_DAYS))),
                "plant": plant,
                "region": PLANTS[plant][0],
                "product": {"line": product, "model": f"{product[:1]}{rng.randint(100, 140)}"},
                "reason": rng.choice(reasons),
                "status": rng.choices(["Closed", "Open", "Rejected"], weights=[7, 2, 1])[0],
                "cost": round(max(20, rng.gauss(212, 80)), 2),
                "customer": {"name": name, "email": f"{name.lower().replace(' ', '')}@example.com"},
            }
        )
    return documents


def receivables(today: date) -> list[dict]:
    documents = []
    for index, month in enumerate(complete_months(today)):
        for region, size in REGION_SIZE.items():
            for channel, share in CHANNELS.items():
                rng = random.Random(f"receivables-{month}-{region}-{channel}")
                total = 5_900_000 * size * share * rng.gauss(1, 0.05)
                overdue = total * max(0.02, rng.gauss(0.088 + 0.0012 * index, 0.012))
                documents.append(
                    {
                        "month": _moment(month),
                        "region": region,
                        "channel": channel,
                        "balance": {"total": round(total, 2), "overdue": round(overdue, 2)},
                    }
                )
    return documents
