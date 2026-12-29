"""Connector catalogue, construction and the circuit breaker."""

import threading
import time
from contextlib import contextmanager

from ..config import get_settings
from ..errors import Invalid, SourceUnavailable
from ..models import Connection
from ..security.secrets import secret_store
from .databricks import DatabricksConnector
from .mongodb import MongoConnector

CATALOGUE = [
    {
        "id": "databricks",
        "name": "Azure Databricks",
        "description": "Unity Catalog tables and views through a SQL warehouse",
        "available": True,
        "fields": [
            {"name": "host", "label": "Workspace address", "placeholder": "adb-1234567890123456.7.azuredatabricks.net", "required": True},
            {"name": "warehouse_id", "label": "SQL warehouse ID", "required": True},
            {"name": "client_id", "label": "Service principal client ID", "required": True},
        ],
        "secret": {"label": "Service principal secret", "expires": True},
        "capabilities": ["test", "discover", "profile", "query", "cancel"],
    },
    {
        "id": "mongodb",
        "name": "MongoDB Atlas",
        "description": "Collections and nested fields through a read-only database user",
        "available": True,
        "fields": [
            {"name": "databases", "label": "Databases to use, separated by commas", "required": False},
        ],
        "secret": {"label": "Connection string", "expires": False},
        "capabilities": ["test", "discover", "profile", "query"],
    },
    *(
        {"id": name.lower().replace(" ", "_"), "name": name, "description": "Planned for phase 2", "available": False,
         "fields": [], "secret": None, "capabilities": []}
        for name in ("Snowflake", "BigQuery", "Amazon Redshift", "Amazon S3", "SQL Server")
    ),
]  # fmt: skip


def connector_info(connector_id: str) -> dict:
    found = next((c for c in CATALOGUE if c["id"] == connector_id and c["available"]), None)
    if not found:
        raise Invalid("This connector is not available")
    return found


def build(connector: str, config: dict, secret: str):
    if connector == "databricks":
        return DatabricksConnector(config, secret)
    if connector == "mongodb":
        return MongoConnector(config, secret)
    if get_settings().sample_data and connector in ("sample_lakehouse", "sample_operations"):
        from .sample import SampleLakehouse, SampleOperations

        return (SampleLakehouse if connector == "sample_lakehouse" else SampleOperations)(config, secret)
    raise Invalid("This connector is not available")


def connector_for(connection: Connection):
    secret = secret_store().get(connection.secret_ref) if connection.secret_ref else ""
    return build(connection.connector, connection.config, secret)


class CircuitBreaker:
    """After three failures in a row a source is left alone for a minute, so others stay fast."""

    THRESHOLD, REST_SECONDS = 3, 60

    def __init__(self):
        self._lock = threading.Lock()
        self._state: dict[str, tuple[int, float]] = {}

    @contextmanager
    def guard(self, connection_id: str):
        with self._lock:
            failures, opened = self._state.get(connection_id, (0, 0.0))
        if failures >= self.THRESHOLD and time.monotonic() - opened < self.REST_SECONDS:
            raise SourceUnavailable("This source is not responding. BIHive will try again within a minute.")
        try:
            yield
        except SourceUnavailable:
            with self._lock:
                failures, _ = self._state.get(connection_id, (0, 0.0))
                self._state[connection_id] = (failures + 1, time.monotonic())
            raise
        with self._lock:
            self._state.pop(connection_id, None)

    def reset(self, connection_id: str) -> None:
        with self._lock:
            self._state.pop(connection_id, None)


breaker = CircuitBreaker()
