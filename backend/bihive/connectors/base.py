"""The interface every connector implements, plus profiling shared by SQL sources."""

import time
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from datetime import date, datetime
from decimal import Decimal
from typing import Protocol

from ..engine.resolve import Ref, Resolved
from ..engine.sql import Dialect, NativeQuery

SAMPLE_ABOVE_ROWS = 1_000_000


@dataclass
class CheckResult:
    name: str
    status: str  # passed, failed, warning, skipped
    message: str
    next_step: str = ""

    def as_dict(self) -> dict:
        return asdict(self)


@dataclass
class FieldInfo:
    path: str
    data_type: str
    source_type: str = ""
    description: str = ""


@dataclass
class DatasetInfo:
    path: str
    label: str
    kind: str
    description: str = ""
    fields: list[FieldInfo] = field(default_factory=list)


@dataclass
class Limits:
    rows: int = 5000
    seconds: int = 60


@dataclass
class ResultHandle:
    columns: list[str]
    rows: list[dict]


class Connector(Protocol):
    def test(self) -> list[CheckResult]: ...
    def discover(self, path: str | None = None) -> list[DatasetInfo]: ...
    def profile(self, path: str, fields: list[FieldInfo], sample_rows: int) -> dict: ...
    def compile(self, plan: Resolved, row_limit: int) -> NativeQuery: ...
    def compile_rows(self, plan: Resolved, refs: list[Ref], row_limit: int) -> NativeQuery: ...
    def execute(self, query: NativeQuery, limits: Limits) -> ResultHandle: ...
    def cancel(self, handle: str) -> None: ...


def plain(value):
    """JSON-safe value with its type kept: numbers stay numbers and dates become ISO text."""
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, datetime):
        return value.date().isoformat() if value.time().isoformat() == "00:00:00" else value.isoformat()
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, float) and value != value:
        return None
    if value is None or isinstance(value, str | int | float | bool):
        return value
    return str(value)


def run_checks(steps: list[tuple[str, Callable[[], CheckResult | None], str]], seconds: int = 30) -> list[CheckResult]:
    """Runs checks in order. After a failure, or when time is up, later checks are skipped."""
    results, stopped, deadline = [], False, time.monotonic() + seconds
    for name, step, next_step in steps:
        if stopped or time.monotonic() > deadline:
            reason = "Not run because an earlier check failed" if stopped else "Not run: the 30-second limit was reached"
            results.append(CheckResult(name, "skipped", reason))
            continue
        try:
            results.append(step() or CheckResult(name, "passed", "OK"))
        except Exception as error:
            results.append(CheckResult(name, "failed", str(error)[:300] or type(error).__name__, next_step))
            stopped = True
    return results


class SqlConnector:
    """Compile and profile for sources that speak SQL. Subclasses provide `execute`."""

    dialect: Dialect
    sample_clause: str

    def compile(self, plan: Resolved, row_limit: int) -> NativeQuery:
        from ..engine.sql import SqlCompiler

        return SqlCompiler(plan, self.dialect).compile(row_limit)

    def compile_rows(self, plan: Resolved, refs: list[Ref], row_limit: int) -> NativeQuery:
        from ..engine.sql import SqlCompiler

        return SqlCompiler(plan, self.dialect).compile_rows(refs, row_limit)

    def execute(self, query: NativeQuery, limits: Limits) -> ResultHandle:
        raise NotImplementedError

    def profile(self, path: str, fields: list[FieldInfo], sample_rows: int) -> dict:
        table, limits = self.dialect.quote(path), Limits(rows=10, seconds=60)
        total = self.execute(NativeQuery("sql", f"SELECT COUNT(*) AS n FROM {table}"), limits).rows[0]["n"]  # noqa: S608  (quoted names)
        total = int(total or 0)
        sampled = total > SAMPLE_ABOVE_ROWS
        source = f"{table} {self.sample_clause.format(rows=int(sample_rows))}" if sampled else table
        statistics = {}
        for start in range(0, len(fields), 25):
            chunk = fields[start : start + 25]
            parts = ["COUNT(*) AS n"]
            for index, item in enumerate(chunk):
                column = self.dialect.quote(item.path)
                parts += [
                    f"COUNT({column}) AS c{index}",
                    f"APPROX_COUNT_DISTINCT({column}) AS d{index}",
                    f"CAST(MIN({column}) AS STRING) AS lo{index}",
                    f"CAST(MAX({column}) AS STRING) AS hi{index}",
                ]
            row = self.execute(NativeQuery("sql", f"SELECT {', '.join(parts)} FROM {source}"), limits).rows[0]  # noqa: S608
            seen = int(row["n"] or 0)
            for index, item in enumerate(chunk):
                filled = int(row[f"c{index}"] or 0)
                statistics[item.path] = {
                    "null_rate": round(1 - filled / seen, 4) if seen else 0,
                    "distinct": int(row[f"d{index}"] or 0),
                    "min": row[f"lo{index}"],
                    "max": row[f"hi{index}"],
                }
        return {"row_count": total, "sampled": sampled, "fields": statistics}
