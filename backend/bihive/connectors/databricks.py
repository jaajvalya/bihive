"""Azure Databricks: Statement Execution API on a SQL warehouse, signed in as a service principal."""

import re
import threading
import time

import httpx
import pyarrow as pa

from ..engine.sql import DATABRICKS, NativeQuery
from ..errors import QueryTimeout, SourceUnavailable
from .base import CheckResult, DatasetInfo, FieldInfo, Limits, ResultHandle, SqlConnector, plain, run_checks

INLINE_ROWS = 10_000  # inline results are cancelled by the service above 25 MiB
_HOST = re.compile(r"^adb-\d+\.\d+\.azuredatabricks\.(net|us|cn)$")
_tokens: dict[tuple[str, str], tuple[str, float]] = {}
_token_lock = threading.Lock()


def data_type(source: str) -> str:
    source = source.lower()
    if source.startswith(("tinyint", "smallint", "int", "bigint", "long", "short", "byte")):
        return "integer"
    if source.startswith(("decimal", "double", "float")):
        return "number"
    if source.startswith("timestamp"):
        return "datetime"
    return {"date": "date", "boolean": "boolean"}.get(source, "string")


class DatabricksConnector(SqlConnector):
    dialect = DATABRICKS
    sample_clause = "TABLESAMPLE ({rows} ROWS)"

    def __init__(self, config: dict, secret: str, transport: httpx.BaseTransport | None = None):
        self.host = str(config.get("host", "")).removeprefix("https://").strip("/").lower()
        self.warehouse = str(config.get("warehouse_id", ""))
        self.client_id = str(config.get("client_id", ""))
        self._secret = secret
        if not _HOST.match(self.host):
            raise SourceUnavailable("The workspace address should look like adb-1234567890123456.7.azuredatabricks.net")
        self._http = httpx.Client(base_url=f"https://{self.host}", timeout=30, transport=transport)
        self._download = httpx.Client(timeout=60, transport=transport)

    def _token(self) -> str:
        """Tokens last one hour and are renewed five minutes before they expire."""
        with _token_lock:
            token, expires = _tokens.get((self.host, self.client_id), ("", 0.0))
            if time.time() < expires - 300:
                return token
            reply = self._http.post(
                "/oidc/v1/token",
                data={"grant_type": "client_credentials", "scope": "all-apis"},
                auth=(self.client_id, self._secret),
            )
            if reply.status_code != 200:
                raise SourceUnavailable("Databricks did not accept the client ID and secret")
            body = reply.json()
            _tokens[(self.host, self.client_id)] = (body["access_token"], time.time() + body.get("expires_in", 3600))
            return body["access_token"]

    def _call(self, method: str, path: str, **options) -> dict:
        for attempt in range(3):
            try:
                reply = self._http.request(
                    method, path, headers={"Authorization": f"Bearer {self._token()}"}, **options
                )
            except httpx.TransportError as error:
                if attempt == 2 or method != "GET":
                    raise SourceUnavailable("Databricks could not be reached") from error
                time.sleep(0.5 * 2**attempt)
                continue
            if reply.status_code in (429, 503) and attempt < 2:
                time.sleep(min(float(reply.headers.get("Retry-After", 2**attempt)), 10))
                continue
            if reply.status_code >= 400:
                try:
                    message = reply.json().get("message", "")
                except ValueError:
                    message = ""
                raise SourceUnavailable(message[:300] or f"Databricks answered with status {reply.status_code}")
            return reply.json() if reply.content else {}
        raise SourceUnavailable()

    def execute(self, query: NativeQuery, limits: Limits) -> ResultHandle:
        if not re.match(r"^\s*SELECT\b", query.text, re.I) or ";" in re.sub(r"`[^`]*`", "", query.text):
            raise SourceUnavailable("Only single SELECT statements can be sent to Databricks")
        large = limits.rows > INLINE_ROWS
        body = {
            "warehouse_id": self.warehouse,
            "statement": query.text,
            "parameters": [
                {"name": name, "value": _text(value), "type": kind} for name, value, kind in query.params
            ],
            "row_limit": limits.rows,
            "wait_timeout": "10s",
            "on_wait_timeout": "CONTINUE",
            "disposition": "EXTERNAL_LINKS" if large else "INLINE",
            "format": "ARROW_STREAM" if large else "JSON_ARRAY",
        }
        deadline = time.monotonic() + limits.seconds
        reply = self._call("POST", "/api/2.0/sql/statements", json=body)
        statement_id, delay = reply["statement_id"], 0.3
        while reply["status"]["state"] in ("PENDING", "RUNNING"):
            if time.monotonic() > deadline:
                self.cancel(statement_id)
                raise QueryTimeout()
            time.sleep(delay)
            delay = min(delay * 1.5, 3)
            reply = self._call("GET", f"/api/2.0/sql/statements/{statement_id}")
        if reply["status"]["state"] != "SUCCEEDED":
            message = reply["status"].get("error", {}).get("message", "The query failed")
            raise SourceUnavailable(message[:300])
        columns = [(c["name"], c["type_name"]) for c in reply["manifest"]["schema"].get("columns", [])]
        names = [name for name, _ in columns]
        if large:
            return ResultHandle(names, list(self._arrow_rows(statement_id, reply)))
        rows, chunk = [], reply.get("result", {})
        while chunk:
            for values in chunk.get("data_array") or []:
                rows.append({n: _parse(v, kind) for (n, kind), v in zip(columns, values, strict=True)})
            following = chunk.get("next_chunk_internal_link")
            chunk = self._call("GET", following) if following else None
        return ResultHandle(names, rows)

    def _arrow_rows(self, statement_id: str, reply: dict):
        index, links = 0, reply.get("result", {}).get("external_links")
        while links:
            for link in links:
                # The link is already signed. The Databricks token must not be sent to storage.
                content = self._download.get(link["external_link"]).raise_for_status().content
                for batch in pa.ipc.open_stream(content):
                    yield from ({k: plain(v) for k, v in row.items()} for row in batch.to_pylist())
                index = link.get("next_chunk_index")
            if index is None:
                return
            links = self._call("GET", f"/api/2.0/sql/statements/{statement_id}/result/chunks/{index}").get(
                "external_links"
            )

    def cancel(self, handle: str) -> None:
        self._call("POST", f"/api/2.0/sql/statements/{handle}/cancel")

    def _pages(self, path: str, key: str, **params):
        while True:
            reply = self._call("GET", path, params={k: v for k, v in params.items() if v})
            yield from reply.get(key, [])
            params["page_token"] = reply.get("next_page_token")
            if not params["page_token"]:
                return

    def discover(self, path: str | None = None) -> list[DatasetInfo]:
        """No path lists catalogs, "catalog" lists schemas, "catalog.schema" lists tables and views."""
        base, parts = "/api/2.1/unity-catalog", path.split(".") if path else []
        if not parts:
            return [
                DatasetInfo(c["name"], c["name"], "catalog", c.get("comment") or "")
                for c in self._pages(f"{base}/catalogs", "catalogs")
                if c["name"] not in ("system", "samples", "__databricks_internal")
            ]
        if len(parts) == 1:
            return [
                DatasetInfo(s["full_name"], s["name"], "schema", s.get("comment") or "")
                for s in self._pages(f"{base}/schemas", "schemas", catalog_name=parts[0])
                if s["name"] != "information_schema"
            ]
        if len(parts) == 2:
            tables = self._pages(f"{base}/tables", "tables", catalog_name=parts[0], schema_name=parts[1])
            return [self._dataset(t) for t in tables]
        return [self._dataset(self._call("GET", f"{base}/tables/{path}"))]

    @staticmethod
    def _dataset(table: dict) -> DatasetInfo:
        fields = [
            FieldInfo(c["name"], data_type(c["type_text"]), c["type_text"], c.get("comment") or "")
            for c in table.get("columns", [])
        ]
        kind = "view" if "VIEW" in table.get("table_type", "") else "table"
        return DatasetInfo(table["full_name"], table["name"], kind, table.get("comment") or "", fields)

    def test(self) -> list[CheckResult]:
        def network():
            try:
                self._http.get("/oidc/.well-known/oauth-authorization-server")
            except httpx.TransportError as error:
                raise SourceUnavailable("The workspace address could not be reached") from error

        def permission():
            self._call("GET", f"/api/2.0/sql/warehouses/{self.warehouse}")
            if not self.discover():
                raise SourceUnavailable("The service principal cannot see any catalog")

        def sample():
            self.execute(NativeQuery("sql", "SELECT 1 AS ok"), Limits(rows=1, seconds=20))

        return run_checks(
            [
                ("Network", network, "Check the workspace address and the private link or firewall rule."),
                ("Sign-in", lambda: self._token() and None, "Check the client ID and create a new secret if it expired."),
                ("Permission", permission, "Grant CAN USE on the warehouse, and USE CATALOG, USE SCHEMA and SELECT on the data."),
                ("Sample query", sample, "Check that the SQL warehouse is running or allowed to start."),
            ]
        )


def _text(value) -> str | None:
    if value is None:
        return None
    if isinstance(value, bool):
        return "true" if value else "false"
    return value.isoformat() if hasattr(value, "isoformat") else str(value)


def _parse(value: str | None, kind: str):
    if value is None:
        return None
    if kind in ("BYTE", "SHORT", "INT", "LONG"):
        return int(value)
    if kind in ("FLOAT", "DOUBLE", "DECIMAL"):
        return plain(float(value))
    if kind == "BOOLEAN":
        return value == "true"
    return value
