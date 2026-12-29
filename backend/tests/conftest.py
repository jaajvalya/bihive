"""A seeded database is built once and copied for each test module, so modules cannot affect each other."""

import os
import shutil
import tempfile
from pathlib import Path

FOLDER = Path(tempfile.mkdtemp(prefix="bihive-tests-"))
os.environ.update(BIHIVE_DATA_DIR=str(FOLDER), BIHIVE_ENVIRONMENT="test", BIHIVE_EMBEDDED_WORKER="false", BIHIVE_DATABASE_URL="")
for name in ("BIHIVE_RATE_LIMIT_PER_MINUTE", "BIHIVE_AI_RATE_LIMIT_PER_MINUTE", "BIHIVE_SIGN_IN_LIMIT_PER_MINUTE"):
    os.environ[name] = "100000"

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import select  # noqa: E402

from bihive import jobs  # noqa: E402
from bihive.app import app  # noqa: E402
from bihive.db import SessionLocal, engine  # noqa: E402
from bihive.engine.cache import cache  # noqa: E402
from bihive.models import UserAccount  # noqa: E402
from bihive.seed import prepare_local  # noqa: E402

API = "/api/v1"


def pytest_sessionfinish():
    engine.dispose()
    shutil.rmtree(FOLDER, ignore_errors=True)


@pytest.fixture(scope="session")
def template():
    prepare_local()
    engine.dispose()
    copy = FOLDER / "template.db"
    with engine.connect() as connection:
        connection.exec_driver_sql("PRAGMA wal_checkpoint(TRUNCATE)")
    engine.dispose()
    shutil.copy(FOLDER / "bihive.db", copy)
    return copy


@pytest.fixture(scope="module", autouse=True)
def database(template):
    engine.dispose()
    for suffix in ("-wal", "-shm"):
        (FOLDER / f"bihive.db{suffix}").unlink(missing_ok=True)
    shutil.copy(template, FOLDER / "bihive.db")
    cache()._data.clear()
    yield
    engine.dispose()


@pytest.fixture
def db():
    with SessionLocal() as session:
        yield session
        session.rollback()


class Person:
    """A signed-in browser: keeps the cookie and sends the CSRF token."""

    def __init__(self, name: str):
        self.client = TestClient(app, base_url="http://localhost:8000", raise_server_exceptions=True)
        with SessionLocal() as session:
            self.id = session.scalar(select(UserAccount.id).where(UserAccount.display_name == name))
        assert self.client.post(f"{API}/auth/demo", json={"user_id": self.id}).status_code == 200
        self.me = self.client.get(f"{API}/me").json()

    def call(self, method: str, path: str, body=None, *, status: int | None = None, headers=None, **options):
        headers = {"X-CSRF-Token": self.me["csrf_token"], **(headers or {})}
        response = self.client.request(method, f"{API}{path}", json=body, headers=headers, **options)
        if status is not None:
            assert response.status_code == status, response.text
        return response

    def get(self, path, status=200, **options):
        return self.call("GET", path, status=status, **options).json()

    def post(self, path, body=None, status=200, **options):
        return self.call("POST", path, body, status=status, **options).json()

    def put(self, path, body=None, status=200, version=None, **options):
        headers = {"If-Match": str(version)} if version is not None else None
        return self.call("PUT", path, body, status=status, headers=headers, **options).json()

    def delete(self, path, status=204):
        return self.call("DELETE", path, status=status)


NAMES = {
    "viewer": "Grace Lin", "plant_viewer": "Maya Torres", "author": "Daniel Reed", "steward": "Priya Nair",
    "second_steward": "Leo Hartmann", "admin": "Sam Okafor", "auditor": "Elena Petrov",
}  # fmt: skip


@pytest.fixture
def people(database):
    return {role: Person(name) for role, name in NAMES.items()}


for _role, _name in NAMES.items():
    # One fixture for each role, such as `author` or `admin`.
    globals()[_role] = pytest.fixture(name=_role)(lambda database, _name=_name: Person(_name))


def run_jobs(rounds: int = 10) -> None:
    for _ in range(rounds):
        waiting = jobs.due_jobs()
        if not waiting:
            return
        for job_id in waiting:
            jobs.run_job(job_id)


@pytest.fixture
def work():
    return run_jobs
