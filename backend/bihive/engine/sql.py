"""Compiles a resolved plan to one parameterised, read-only SELECT statement."""

from dataclasses import dataclass, field
from datetime import date

from . import formula
from .resolve import Ref, Resolved, ResolvedFilter

GROUP_SIZE = "__n"


@dataclass
class NativeQuery:
    language: str  # sql, mongo
    text: str
    params: list[tuple[str, object, str]] = field(default_factory=list)  # (name, value, type)
    target: str = ""
    pipeline: list | None = None


@dataclass(frozen=True)
class Dialect:
    quote_char: str
    param_prefix: str

    def quote(self, name: str) -> str:
        return ".".join(
            self.quote_char + part.replace(self.quote_char, self.quote_char * 2) + self.quote_char
            for part in name.split(".")
        )


DATABRICKS = Dialect("`", ":")
DUCKDB = Dialect('"', "$")
_COMPARE = {"eq": "=", "ne": "<>", "gt": ">", "gte": ">=", "lt": "<", "lte": "<="}


class SqlCompiler:
    def __init__(self, resolved: Resolved, dialect: Dialect):
        self.r, self.d = resolved, dialect
        self.params: list[tuple[str, object, str]] = []

    def _param(self, value) -> str:
        name = f"p{len(self.params)}"
        kind = (
            "BOOLEAN" if isinstance(value, bool)
            else "DATE" if isinstance(value, date)
            else "BIGINT" if isinstance(value, int)
            else "DOUBLE" if isinstance(value, float)
            else "STRING"
        )  # fmt: skip
        self.params.append((name, value, kind))
        marker = f"{self.d.param_prefix}{name}"
        return f"CAST({marker} AS DATE)" if kind == "DATE" else marker

    def column(self, ref: Ref) -> str:
        return f"{ref.alias}.{self.d.quote(ref.field.path)}"

    def _grain(self, ref: Ref, grain: str) -> str:
        column, shift = self.column(ref), self.r.fiscal_start - 1
        if grain in ("quarter", "year") and shift:
            column = f"{column} - INTERVAL {shift} MONTH"
        return f"CAST(DATE_TRUNC('{grain.upper()}', {column}) AS DATE)"

    def _aggregate(self, slug: str) -> str:
        ref, aggregation = self.r.leaves[slug]
        column = self.column(ref)
        if aggregation == "count_distinct":
            return f"COUNT(DISTINCT {column})"
        if aggregation == "avg_over_time":
            return f"(SUM({column}) / NULLIF(COUNT(DISTINCT {self.column(self.r.time_ref)}), 0))"
        return f"{aggregation.upper()}({column})"

    def _condition(self, item: ResolvedFilter) -> str:
        column, values = self.column(item.ref), item.values
        if item.op in ("in", "not_in"):
            if not values:
                return "1 = 0" if item.op == "in" else "1 = 1"
            listed = ", ".join(self._param(v) for v in values)
            return f"{column} {'NOT IN' if item.op == 'not_in' else 'IN'} ({listed})"
        if not values:
            return "1 = 0"
        if item.op == "between":
            return f"{column} BETWEEN {self._param(values[0])} AND {self._param(values[1])}"
        if item.op == "contains":
            return f"CONTAINS(LOWER({column}), {self._param(str(values[0]).lower())})"
        return f"{column} {_COMPARE[item.op]} {self._param(values[0])}"

    def _from_where(self) -> list[str]:
        lines = [f"FROM {self.d.quote(self.r.dataset.path)} AS t0"]
        for join in self.r.joins:
            keys = " AND ".join(
                f"t0.{self.d.quote(left)} = {join.alias}.{self.d.quote(right)}" for left, right in join.keys
            )
            lines.append(f"LEFT JOIN {self.d.quote(join.dataset.path)} AS {join.alias} ON {keys}")
        conditions = []
        if self.r.start:
            column = self.column(self.r.time_ref)
            conditions += [f"{column} >= {self._param(self.r.start)}", f"{column} < {self._param(self.r.end)}"]
        conditions += [self._condition(f) for f in self.r.filters]
        if conditions:
            lines.append("WHERE " + "\n  AND ".join(conditions))
        return lines

    def compile(self, row_limit: int) -> NativeQuery:
        selected, groups = [], []
        for dimension in self.r.dimensions:
            expression = (
                self._grain(dimension.ref, dimension.grain) if dimension.grain else self.column(dimension.ref)
            )
            groups.append(expression)
            selected.append(f"{expression} AS {self.d.quote(dimension.key)}")
        for measure in self.r.measures:
            selected.append(f"{formula.to_sql(measure.tree, self._aggregate)} AS {self.d.quote(measure.key)}")
        selected.append(f"COUNT(*) AS {self.d.quote(GROUP_SIZE)}")
        lines = ["SELECT " + ",\n       ".join(selected), *self._from_where()]
        if groups:
            lines.append("GROUP BY " + ", ".join(groups))
        if self.r.sort:
            order = ", ".join(f"{self.d.quote(key)} {way.upper()} NULLS LAST" for key, way in self.r.sort)
            lines.append("ORDER BY " + order)
        lines.append(f"LIMIT {int(row_limit)}")
        return NativeQuery("sql", "\n".join(lines), self.params)

    def compile_rows(self, refs: list[Ref], row_limit: int) -> NativeQuery:
        selected = [f"{self.column(ref)} AS {self.d.quote_char}c{i}{self.d.quote_char}" for i, ref in enumerate(refs)]
        lines = ["SELECT " + ", ".join(selected or ["1 AS c0"]), *self._from_where()]
        if self.r.time_ref:
            lines.append(f"ORDER BY {self.column(self.r.time_ref)} DESC")
        lines.append(f"LIMIT {int(row_limit)}")
        return NativeQuery("sql", "\n".join(lines), self.params)
