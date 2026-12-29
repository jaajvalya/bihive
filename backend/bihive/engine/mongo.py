"""Compiles a resolved plan to a MongoDB aggregation pipeline built only from allowed stages."""

import json
import re
from datetime import UTC, date, datetime

from ..errors import PlanError
from . import formula
from .resolve import Ref, Resolved, ResolvedFilter
from .sql import GROUP_SIZE, NativeQuery

ALLOWED_STAGES = {"$match", "$group", "$project", "$sort", "$limit", "$lookup", "$unwind", "$sample"}
BANNED = {"$out", "$merge", "$function", "$where", "$accumulator"}
_COMPARE = {"eq": "$eq", "ne": "$ne", "gt": "$gt", "gte": "$gte", "lt": "$lt", "lte": "$lte"}
_SIZE = {"month": 1, "quarter": 3, "year": 12}


def check_pipeline(pipeline: list) -> None:
    """Refuses anything that could write or run code, however deeply it is nested."""

    def walk(node):
        if isinstance(node, dict):
            for key, value in node.items():
                if key in BANNED:
                    raise PlanError(f"The stage {key} is not allowed")
                walk(value)
        elif isinstance(node, list):
            for value in node:
                walk(value)

    for stage in pipeline:
        if not isinstance(stage, dict) or len(stage) != 1 or next(iter(stage)) not in ALLOWED_STAGES:
            raise PlanError("The query uses a stage that is not allowed")
        walk(stage)


def split_path(path: str) -> tuple[str, str, str | None]:
    """"db.collection" or "db.collection#items" for a child dataset made from an array."""
    database, _, rest = path.partition(".")
    collection, _, array = rest.partition("#")
    return database, collection, array or None


def _native(value):
    return datetime(value.year, value.month, value.day, tzinfo=UTC) if type(value) is date else value


class MongoCompiler:
    def __init__(self, resolved: Resolved):
        self.r = resolved

    def path(self, ref: Ref) -> str:
        return ref.field.path if ref.alias == "t0" else f"{ref.alias}.{ref.field.path}"

    def _condition(self, item: ResolvedFilter) -> dict:
        path, values = self.path(item.ref), [_native(v) for v in item.values]
        if item.op == "in":
            return {path: {"$in": values}}
        if item.op == "not_in":
            return {path: {"$nin": values}}
        if not values:
            return {path: {"$in": []}}
        if item.op == "between":
            return {path: {"$gte": values[0], "$lte": values[1]}}
        if item.op == "contains":
            return {path: {"$regex": re.escape(str(values[0])), "$options": "i"}}
        return {path: {_COMPARE[item.op]: values[0]}}

    def _grain(self, ref: Ref, grain: str):
        source = f"${self.path(ref)}"
        if grain == "day":
            return {"$dateToString": {"format": "%Y-%m-%d", "date": source}}
        if grain == "week":
            return {"$dateToString": {"format": "%G-%V", "date": source}}
        # Whole months since year 0, shifted to the fiscal calendar and divided into periods.
        months = {"$add": [{"$multiply": [{"$year": source}, 12]}, {"$month": source}]}
        shifted = {"$subtract": [months, self.r.fiscal_start]}
        return {"$floor": {"$divide": [shifted, _SIZE[grain]]}}

    def _match_stages(self) -> list:
        database, collection, array = split_path(self.r.dataset.path)
        stages, base, joined = [], [], []
        if array:
            stages.append({"$unwind": f"${array}"})
        if self.r.start:
            path = self.path(self.r.time_ref)
            base.append({path: {"$gte": _native(self.r.start), "$lt": _native(self.r.end)}})
        for item in self.r.filters:
            (base if item.ref.alias == "t0" else joined).append(self._condition(item))
        if base:
            stages.append({"$match": {"$and": base}})
        for join in self.r.joins:
            left, right = join.keys[0]
            stages += [
                {"$lookup": {"from": split_path(join.dataset.path)[1], "localField": left, "foreignField": right, "as": join.alias}},
                {"$unwind": {"path": f"${join.alias}", "preserveNullAndEmptyArrays": True}},
            ]
            for more_left, more_right in join.keys[1:]:
                joined.append({"$expr": {"$eq": [f"${more_left}", f"${join.alias}.{more_right}"]}})
        if joined:
            stages.append({"$match": {"$and": joined}})
        return stages

    def _finish(self, stages: list) -> NativeQuery:
        check_pipeline(stages)
        database, collection, _ = split_path(self.r.dataset.path)
        text = f"db.{collection}.aggregate({json.dumps(stages, indent=2, default=str)})"
        return NativeQuery("mongo", text, target=f"{database}.{collection}", pipeline=stages)

    def compile(self, row_limit: int) -> NativeQuery:
        accumulators: dict = {GROUP_SIZE: {"$sum": 1}}
        expressions: dict = {}
        for index, (slug, (ref, aggregation)) in enumerate(self.r.leaves.items()):
            source, name = f"${self.path(ref)}", f"a{index}"
            if aggregation == "count":
                present = {"$ne": [{"$ifNull": [source, None]}, None]}
                accumulators[name] = {"$sum": {"$cond": [present, 1, 0]}}
            elif aggregation == "count_distinct":
                accumulators[name] = {"$addToSet": source}
            elif aggregation == "avg_over_time":
                accumulators[name] = {"$sum": source}
                accumulators[f"{name}t"] = {"$addToSet": f"${self.path(self.r.time_ref)}"}
            else:
                accumulators[name] = {f"${aggregation}": source}
            expressions[slug] = f"${name}"
            if aggregation == "count_distinct":
                expressions[slug] = {"$size": f"${name}"}
            if aggregation == "avg_over_time":
                expressions[slug] = {"$divide": [f"${name}", {"$size": f"${name}t"}]}
        keys = {}
        for index, dimension in enumerate(self.r.dimensions):
            keys[f"d{index}"] = (
                self._grain(dimension.ref, dimension.grain) if dimension.grain else f"${self.path(dimension.ref)}"
            )
        shown = {d.key: f"$_id.d{i}" for i, d in enumerate(self.r.dimensions)}
        shown |= {m.key: formula.to_mongo(m.tree, lambda s: expressions[s]) for m in self.r.measures}
        stages = [
            *self._match_stages(),
            {"$group": {"_id": keys or None, **accumulators}},
            {"$project": {"_id": 0, GROUP_SIZE: 1, **shown}},
        ]
        if self.r.sort:
            stages.append({"$sort": {key: 1 if way == "asc" else -1 for key, way in self.r.sort}})
        return self._finish([*stages, {"$limit": int(row_limit)}])

    def compile_rows(self, refs: list[Ref], row_limit: int) -> NativeQuery:
        stages = self._match_stages()
        if self.r.time_ref:
            stages.append({"$sort": {self.path(self.r.time_ref): -1}})
        stages.append({"$limit": int(row_limit)})
        stages.append({"$project": {"_id": 0, **{f"c{i}": f"${self.path(ref)}" for i, ref in enumerate(refs)}}})
        return self._finish(stages)


def read_bucket(value, grain: str, fiscal_start: int) -> date | None:
    """Turns a grouped time value from either source into the first day of its period."""
    if value is None:
        return None
    if isinstance(value, datetime):
        value = value.date()
    if isinstance(value, date):
        if grain in ("quarter", "year") and fiscal_start > 1:
            index = value.year * 12 + value.month - 1 + fiscal_start - 1
            return date(index // 12, index % 12 + 1, 1)
        return value
    if grain == "week":
        year, week = str(value).split("-")
        return date.fromisocalendar(int(year), int(week), 1)
    if grain == "day":
        return date.fromisoformat(str(value)[:10])
    index = int(value) * _SIZE[grain] + fiscal_start - 1
    return date(index // 12, index % 12 + 1, 1)
