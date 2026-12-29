"""Local sample sources. They run the same compilers as the real connectors, on DuckDB and mongomock."""

import threading
from datetime import date

from .. import sampledata
from ..engine.sql import DUCKDB, NativeQuery
from ..errors import QueryTimeout, SourceUnavailable
from .base import CheckResult, DatasetInfo, FieldInfo, Limits, ResultHandle, SqlConnector, plain
from .mongodb import MongoConnector

_lock = threading.Lock()
_duckdb: dict = {}
_mongo: dict = {}

TABLES = {
    "manufacturing.production.daily_output": "Daily output for each plant, line and shift",
    "manufacturing.reference.plants": "Plants with region and country",
    "commercial.sales.monthly_sales": "Monthly sales, plan and order fulfilment",
    "supply.inventory.monthly_stock": "Month-end stock, usage and purchasing by part group",
}


def _database():
    """One in-memory database for each day, so new sample days appear without a restart."""
    import duckdb
    import pyarrow as pa

    today = date.today()
    with _lock:
        if today not in _duckdb:
            connection = duckdb.connect()
            builders = {
                "manufacturing.production.daily_output": sampledata.production_rows(today),
                "manufacturing.reference.plants": sampledata.plant_rows(),
                "commercial.sales.monthly_sales": sampledata.sales_rows(today),
                "supply.inventory.monthly_stock": sampledata.stock_rows(today),
            }
            for path, rows in builders.items():
                catalog, schema, _ = path.split(".")
                connection.execute(f"ATTACH IF NOT EXISTS ':memory:' AS {catalog}")
                connection.execute(f"CREATE SCHEMA IF NOT EXISTS {catalog}.{schema}")
                connection.register("incoming", pa.table(rows))
                connection.execute(f"CREATE TABLE {path} AS SELECT * FROM incoming")  # noqa: S608
                connection.unregister("incoming")
            _duckdb.clear()
            _duckdb[today] = connection
        return _duckdb[today]


class SampleLakehouse(SqlConnector):
    dialect = DUCKDB
    sample_clause = "USING SAMPLE {rows} ROWS"

    def __init__(self, config: dict, secret: str):
        pass

    def execute(self, query: NativeQuery, limits: Limits) -> ResultHandle:
        import duckdb

        cursor = _database().cursor()
        timer = threading.Timer(limits.seconds, cursor.interrupt)
        timer.start()
        try:
            cursor.execute(query.text, {name: value for name, value, _ in query.params} or None)
            names = [column[0] for column in cursor.description]
            rows = [dict(zip(names, map(plain, row), strict=True)) for row in cursor.fetchall()]
        except duckdb.InterruptException as error:
            raise QueryTimeout() from error
        except duckdb.Error as error:
            raise SourceUnavailable(f"The sample source refused the query: {str(error)[:200]}") from error
        finally:
            timer.cancel()
            cursor.close()
        return ResultHandle(names, rows)

    def cancel(self, handle: str) -> None:
        """Queries are interrupted by their own timer."""

    def discover(self, path: str | None = None) -> list[DatasetInfo]:
        depth = len(path.split(".")) if path else 0
        inside = [p for p in TABLES if not path or p == path or p.startswith(path + ".")]
        if depth < 2:
            kind = ("catalog", "schema")[depth]
            names = dict.fromkeys(".".join(p.split(".")[: depth + 1]) for p in inside)
            return [DatasetInfo(name, name.split(".")[-1], kind) for name in names]
        return [self._table(p) for p in inside]

    def _table(self, path: str) -> DatasetInfo:
        kinds = {"DATE": "date", "VARCHAR": "string", "BIGINT": "integer", "INTEGER": "integer", "DOUBLE": "number"}
        cursor = _database().cursor()
        rows = cursor.execute(f"DESCRIBE {path}").fetchall()
        cursor.close()
        fields = [FieldInfo(r[0], kinds.get(r[1], "string"), r[1]) for r in rows]
        return DatasetInfo(path, path.split(".")[-1], "table", TABLES[path], fields)

    def test(self) -> list[CheckResult]:
        return _sample_checks()


class SampleOperations(MongoConnector):
    def __init__(self, config: dict, secret: str):
        super().__init__({"databases": "service,finance"}, "sample")

    def _client(self):
        import mongomock

        today = date.today()
        with _lock:
            if today not in _mongo:
                client = mongomock.MongoClient(tz_aware=True)
                client["service"]["warranty_monthly"].insert_many(sampledata.warranty_monthly(today))
                client["service"]["warranty_claims"].insert_many(sampledata.warranty_claims(today))
                client["finance"]["receivables"].insert_many(sampledata.receivables(today))
                _mongo.clear()
                _mongo[today] = client
            return _mongo[today]

    def test(self) -> list[CheckResult]:
        return _sample_checks()


def _sample_checks() -> list[CheckResult]:
    names = ("Network", "Sign-in", "Permission", "Sample query")
    return [CheckResult(name, "passed", "Sample source, no network needed") for name in names]
