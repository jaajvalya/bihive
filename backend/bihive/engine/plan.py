"""The query plan: one structure for every chart, KPI, report and AI result.

A plan names approved terms, never tables, so the same plan works for every source.
"""

from datetime import date, timedelta
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

GRAINS = ("day", "week", "month", "quarter", "year")
AGGREGATIONS = ("sum", "avg", "min", "max", "count", "count_distinct", "avg_over_time")
Grain = Literal["day", "week", "month", "quarter", "year"]
Op = Literal["eq", "ne", "in", "not_in", "gt", "gte", "lt", "lte", "between", "contains"]


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Measure(_Strict):
    indicator: str | None = None
    version: int | None = None
    term: str | None = None

    @model_validator(mode="after")
    def _one(self):
        if bool(self.indicator) == bool(self.term):
            raise ValueError("A measure names either an indicator or a term")
        return self

    @property
    def key(self) -> str:
        return self.indicator or self.term


class Filter(_Strict):
    term: str
    op: Op = "in"
    value: Any
    # Dashboard filters are optional: a tile that cannot use one says so instead of failing.
    optional: bool = False


class Period(_Strict):
    last: int | None = Field(default=None, ge=1, le=1000)
    unit: Grain = "month"
    start: date | None = None
    end: date | None = None  # inclusive

    @model_validator(mode="after")
    def _shape(self):
        if self.last is None and (self.start is None or self.end is None):
            raise ValueError("Give a number of recent periods, or a start and end date")
        if self.start and self.end and self.start > self.end:
            raise ValueError("The period starts after it ends")
        return self


class Sort(_Strict):
    by: str
    dir: Literal["asc", "desc"] = "asc"


class QueryPlan(_Strict):
    dataset: str | None = None
    measures: list[Measure] = Field(default_factory=list, max_length=12)
    dimensions: list[str] = Field(default_factory=list, max_length=4)
    filters: list[Filter] = Field(default_factory=list, max_length=30)
    period: Period | None = None
    sort: list[Sort] = Field(default_factory=list, max_length=4)
    limit: int = Field(default=1000, ge=1, le=5000)

    @model_validator(mode="after")
    def _unique(self):
        keys = [m.key for m in self.measures] + self.dimensions
        if not keys:
            raise ValueError("Choose at least one measure or breakdown")
        if len(keys) != len(set(keys)):
            raise ValueError("The same measure or breakdown appears twice")
        if sum(d in GRAINS for d in self.dimensions) > 1:
            raise ValueError("Use one time breakdown at a time")
        return self


def month_shift(day: date, months: int) -> date:
    index = day.year * 12 + day.month - 1 + months
    return date(index // 12, index % 12 + 1, 1)


def period_start(day: date, grain: str, fiscal_start: int = 1) -> date:
    """First day of the period that contains `day`. Quarters and years follow the fiscal calendar."""
    if grain == "day":
        return day
    if grain == "week":
        return day - timedelta(days=day.weekday())
    size = {"month": 1, "quarter": 3, "year": 12}[grain]
    offset = fiscal_start - 1
    index = day.year * 12 + day.month - 1 - offset
    index = index // size * size + offset
    return date(index // 12, index % 12 + 1, 1)


def next_period(start: date, grain: str, count: int = 1) -> date:
    if grain == "day":
        return start + timedelta(days=count)
    if grain == "week":
        return start + timedelta(weeks=count)
    return month_shift(start, count * {"month": 1, "quarter": 3, "year": 12}[grain])


def period_bounds(period: Period, today: date, fiscal_start: int = 1) -> tuple[date, date]:
    """Returns the first day and the day after the last one. "Last 12 months" includes this month."""
    if period.start and period.end:
        return period.start, period.end + timedelta(days=1)
    current = period_start(today, period.unit, fiscal_start)
    return next_period(current, period.unit, -(period.last - 1)), next_period(current, period.unit)


def previous_period(period: Period, today: date, fiscal_start: int = 1) -> Period:
    start, end = period_bounds(period, today, fiscal_start)
    if period.last:
        earlier = next_period(start, period.unit, -period.last)
        return Period(start=earlier, end=start - timedelta(days=1))
    return Period(start=start - (end - start), end=start - timedelta(days=1))
