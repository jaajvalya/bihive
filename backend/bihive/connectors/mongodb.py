"""MongoDB Atlas: the official driver, aggregation pipelines only, analytics or secondary nodes first."""

import threading
from collections import Counter, defaultdict
from datetime import datetime

from bson import ObjectId
from pymongo import MongoClient
from pymongo.errors import (
    ConfigurationError,
    ConnectionFailure,
    ExecutionTimeout,
    InvalidURI,
    OperationFailure,
    PyMongoError,
)
from pymongo.read_preferences import SecondaryPreferred

from ..engine.mongo import MongoCompiler, check_pipeline, split_path
from ..engine.resolve import Ref, Resolved
from ..engine.sql import NativeQuery
from ..errors import QueryTimeout, SourceUnavailable
from .base import (
    SAMPLE_ABOVE_ROWS,
    CheckResult,
    DatasetInfo,
    FieldInfo,
    Limits,
    ResultHandle,
    plain,
    run_checks,
)

SCHEMA_SAMPLE = 1000
WRITE_ACTIONS = {"insert", "update", "remove", "createCollection", "dropCollection", "dropDatabase", "createIndex"}
SYSTEM_DATABASES = {"admin", "local", "config"}
# Atlas labels analytics nodes. The empty tag set falls back to any secondary, then the primary.
READ_PREFERENCE = SecondaryPreferred(tag_sets=[{"nodeType": "ANALYTICS"}, {}])

_clients: dict[str, MongoClient] = {}
_lock = threading.Lock()


def infer_type(value) -> str:
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, int):
        return "integer"
    if isinstance(value, float):
        return "number"
    if isinstance(value, datetime):
        return "datetime"
    return "string"


def infer_schema(documents: list[dict]) -> tuple[dict[str, Counter], dict[str, list[dict]]]:
    """Nested fields become paths. Arrays of documents are returned separately as child datasets."""
    types: dict[str, Counter] = defaultdict(Counter)
    children: dict[str, list[dict]] = defaultdict(list)

    def walk(node: dict, prefix: str):
        for key, value in node.items():
            path = f"{prefix}{key}"
            if isinstance(value, dict):
                walk(value, f"{path}.")
            elif isinstance(value, list):
                if value and isinstance(value[0], dict):
                    children[path] += [v for v in value if isinstance(v, dict)]
            elif value is not None:
                types[path][infer_type(value)] += 1

    for document in documents:
        walk({k: v for k, v in document.items() if k != "_id"}, "")
    return types, children


def _field_list(types: dict[str, Counter], prefix: str = "") -> list[FieldInfo]:
    fields = []
    for path, seen in types.items():
        kinds = set(seen)
        kind = "number" if kinds == {"integer", "number"} else seen.most_common(1)[0][0]
        note = "" if len(kinds) == 1 or kinds == {"integer", "number"} else "Mixed types found: " + ", ".join(sorted(kinds))
        fields.append(FieldInfo(prefix + path, kind, "/".join(sorted(kinds)), note))
    return fields


class MongoConnector:
    def __init__(self, config: dict, secret: str):
        self._uri = secret
        self.databases = [d.strip() for d in str(config.get("databases", "")).split(",") if d.strip()]

    def _client(self) -> MongoClient:
        with _lock:
            if self._uri not in _clients:
                try:
                    _clients[self._uri] = MongoClient(
                        self._uri, serverSelectionTimeoutMS=8000, connectTimeoutMS=8000, appname="BIHive"
                    )
                except (InvalidURI, ConfigurationError) as error:
                    raise SourceUnavailable("The connection string is not valid") from error
            return _clients[self._uri]

    def _collection(self, target: str):
        database, collection, _ = split_path(target)
        return self._client()[database].get_collection(collection, read_preference=READ_PREFERENCE)

    def compile(self, plan: Resolved, row_limit: int) -> NativeQuery:
        return MongoCompiler(plan).compile(row_limit)

    def compile_rows(self, plan: Resolved, refs: list[Ref], row_limit: int) -> NativeQuery:
        return MongoCompiler(plan).compile_rows(refs, row_limit)

    def execute(self, query: NativeQuery, limits: Limits) -> ResultHandle:
        check_pipeline(query.pipeline)
        try:
            cursor = self._collection(query.target).aggregate(
                query.pipeline, maxTimeMS=limits.seconds * 1000, allowDiskUse=True
            )
            rows = [{k: plain(v) for k, v in row.items()} for row in cursor]
        except ExecutionTimeout as error:
            raise QueryTimeout() from error
        except ConnectionFailure as error:
            raise SourceUnavailable("MongoDB Atlas could not be reached") from error
        except PyMongoError as error:
            raise SourceUnavailable(f"MongoDB refused the query: {str(error)[:200]}") from error
        return ResultHandle(list(rows[0]) if rows else [], rows)

    def cancel(self, handle: str) -> None:
        """Queries carry a server-side time limit, so an abandoned one ends by itself."""

    def discover(self, path: str | None = None) -> list[DatasetInfo]:
        """No path lists databases, "database" lists collections and "database.collection" its fields."""
        client = self._client()
        if not path:
            names = self.databases or [n for n in client.list_database_names() if n not in SYSTEM_DATABASES]
            return [DatasetInfo(name, name, "database") for name in names]
        database, _, collection = path.partition(".")
        if self.databases and database not in self.databases:
            return []
        if collection:
            return self._collection_datasets(path)
        names = sorted(n for n in client[database].list_collection_names() if not n.startswith("system."))
        return [info for name in names for info in self._collection_datasets(f"{database}.{name}")]

    def _collection_datasets(self, path: str) -> list[DatasetInfo]:
        parent = path.partition("#")[0]
        documents = list(self._collection(parent).aggregate([{"$sample": {"size": SCHEMA_SAMPLE}}], maxTimeMS=20000))
        types, children = infer_schema(documents)
        label = parent.partition(".")[2]
        found = [DatasetInfo(parent, label, "collection", "", _field_list(types))]
        for array, items in children.items():
            child_types, _ = infer_schema(items)
            fields = _field_list(types) + _field_list(child_types, f"{array}.")
            found.append(DatasetInfo(f"{parent}#{array}", f"{label} / {array}", "collection", f"One row for each item in {array}", fields))
        return [f for f in found if "#" not in path or f.path == path]

    def profile(self, path: str, fields: list[FieldInfo], sample_rows: int) -> dict:
        _, _, array = split_path(path)
        collection = self._collection(path)
        total = collection.estimated_document_count()
        sampled = total > min(sample_rows, SAMPLE_ABOVE_ROWS)
        stages = [{"$sample": {"size": sample_rows}}] if sampled else []
        if array:
            stages.append({"$unwind": f"${array}"})
        seen, filled = 0, Counter()
        values: dict[str, set] = defaultdict(set)
        low: dict = {}
        high: dict = {}
        for document in collection.aggregate(stages, maxTimeMS=60000):
            seen += 1
            for item in fields:
                value = document
                for part in item.path.split("."):
                    value = value.get(part) if isinstance(value, dict) else None
                if value is None:
                    continue
                filled[item.path] += 1
                if isinstance(value, ObjectId | list | dict):
                    continue
                if len(values[item.path]) < 10_000:
                    values[item.path].add(value)
                try:
                    low[item.path] = min(low.get(item.path, value), value)
                    high[item.path] = max(high.get(item.path, value), value)
                except TypeError:
                    continue
        return {
            "row_count": seen if array and not sampled else total,
            "sampled": sampled,
            "fields": {
                item.path: {
                    "null_rate": round(1 - filled[item.path] / seen, 4) if seen else 0,
                    "distinct": len(values[item.path]),
                    "min": _short(low.get(item.path)),
                    "max": _short(high.get(item.path)),
                }
                for item in fields
            },
        }

    def test(self) -> list[CheckResult]:
        def network():
            try:
                self._client().admin.command("ping")
            except OperationFailure:
                return None  # reached the server; sign-in is checked next
            except ConnectionFailure as error:
                raise SourceUnavailable("The cluster could not be reached") from error

        def sign_in():
            try:
                self._client().admin.command("connectionStatus")
            except OperationFailure as error:
                raise SourceUnavailable("The database user or password was not accepted") from error

        def permission():
            status = self._client().admin.command("connectionStatus", showPrivileges=True)
            granted = {a for p in status["authInfo"].get("authenticatedUserPrivileges", []) for a in p["actions"]}
            if granted & WRITE_ACTIONS:
                return CheckResult(
                    "Permission", "warning", "This user can write to the database. BIHive only reads.",
                    "Use a database user with the read role only.",
                )  # fmt: skip
            return CheckResult("Permission", "passed", "The user is read-only")

        def sample():
            for database in self.discover():
                for name in self._client()[database.path].list_collection_names():
                    list(self._collection(f"{database.path}.{name}").aggregate([{"$limit": 1}], maxTimeMS=8000))
                    return None
            raise SourceUnavailable("No collection is visible to this user")

        return run_checks(
            [
                ("Network", network, "Check the private endpoint or the Atlas IP access list."),
                ("Sign-in", sign_in, "Check the user name and password in the connection string."),
                ("Permission", permission, "Give the user the read role on the databases BIHive needs."),
                ("Sample query", sample, "Give the user read access to at least one collection."),
            ]
        )


def _short(value):
    return None if value is None else str(plain(value))[:200]
