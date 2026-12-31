"""Sign-in, users, connections, evidence, jobs and the real connectors against recorded answers."""

import json
from datetime import timedelta

import httpx
import pyotp
import pytest
from sqlalchemy import delete, select, text, update
from sqlalchemy.exc import DatabaseError
from sqlalchemy.orm import Session

from bihive import jobs
from bihive.config import Settings
from bihive.connectors import databricks
from bihive.connectors.base import Limits
from bihive.connectors.registry import breaker
from bihive.db import session_scope, utcnow
from bihive.engine.sql import NativeQuery
from bihive.errors import QueryTimeout, SourceUnavailable
from bihive.models import (
    AlertState,
    AuditEvent,
    Connection,
    Dataset,
    Field,
    Job,
    Notification,
    QueryLog,
    Setting,
    SystemEvent,
)

from .conftest import API, Person

HOST = "adb-1234567890123456.7.azuredatabricks.net"


# --- Responses --------------------------------------------------------------


def test_health_headers_and_problem_format(viewer):
    reply = viewer.client.get(f"{API}/health")
    assert reply.json()["checks"]["database"] == "ok"
    assert "default-src 'self'" in reply.headers["content-security-policy"]
    assert reply.headers["x-content-type-options"] == "nosniff"
    missing = viewer.client.get(f"{API}/nothing", headers={"X-Correlation-ID": "0b9e1df8-7a53-4d9a-9b0a-3a3d1a0b6f11"})
    assert missing.status_code == 404
    assert missing.json()["correlation_id"] == "0b9e1df8-7a53-4d9a-9b0a-3a3d1a0b6f11"
    assert missing.headers["content-type"] == "application/problem+json"


def test_openapi_is_version_3_1(viewer):
    assert viewer.client.get(f"{API}/openapi.json").json()["openapi"].startswith("3.1")


def test_production_refuses_unsafe_settings():
    with pytest.raises(ValueError, match="DEMO_SIGN_IN"):
        Settings(environment="production", _env_file=None)


# --- Sign-in ----------------------------------------------------------------


def test_session_ends_when_idle_or_signed_out(author):
    from bihive.models import LoginSession

    with session_scope() as db:
        db.execute(update(LoginSession).where(LoginSession.user_id == author.id).values(last_seen_at=utcnow() - timedelta(minutes=31)))
    author.get("/me", status=401)
    fresh = Person("Daniel Reed")
    cookie = fresh.client.cookies["bihive_session"]
    fresh.post("/auth/logout")
    fresh.client.cookies.set("bihive_session", cookie)
    fresh.get("/me", status=401)


def test_local_account_is_for_admins_and_needs_password_and_code(admin, viewer):
    admin.post(f"/users/{viewer.id}/local-account", {"password": "correct horse battery 9"}, 422)
    admin.post(f"/users/{admin.id}/local-account", {"password": "short"}, 422)
    made = admin.post(f"/users/{admin.id}/local-account", {"password": "correct horse battery 9"})
    admin.call("PATCH", "/settings", {"local_login_enabled": True}, status=200)
    secret = next(v for v in made.values() if isinstance(v, str) and "secret=" in v).split("secret=")[1].split("&")[0]
    body = {"email": "sam.okafor@example.com", "password": "correct horse battery 9"}
    client = viewer.client
    assert client.post(f"{API}/auth/local", json={**body, "code": "000000"}).status_code == 401
    code = pyotp.TOTP(secret).now()
    assert client.post(f"{API}/auth/local", json={**body, "code": code}).status_code == 200
    assert client.post(f"{API}/auth/local", json={**body, "code": code}).status_code == 401  # a code works once
    for _ in range(5):
        client.post(f"{API}/auth/local", json={**body, "password": "wrong", "code": "000000"})
    locked = client.post(f"{API}/auth/local", json={**body, "code": pyotp.TOTP(secret).at(utcnow() + timedelta(seconds=30))})
    assert locked.status_code == 401


def test_sign_in_from_another_site_is_refused(viewer):
    reply = viewer.client.post(f"{API}/auth/demo", json={"user_id": viewer.id}, headers={"Origin": "https://evil.example"})
    assert reply.status_code == 403


def test_preview_as_another_user_is_logged_and_read_only(admin, plant_viewer, auditor):
    admin.post("/me/preview", {"user_id": plant_viewer.id})
    assert admin.get("/me")["preview"] == {"by": "Sam Okafor"}
    rows = admin.post("/queries", {"plan": {"measures": [{"term": "good_units"}], "dimensions": ["plant"]}})["rows"]
    assert [r["plant"] for r in rows] == ["Plant B"]
    admin.post("/reports", {"form": {"measures": ["net_sales"]}}, 403)
    admin.post("/me/preview", {"user_id": None})
    assert admin.get("/me")["name"] == "Sam Okafor"
    actions = [e["action"] for e in auditor.get("/audit-events?action=preview")["items"]]
    assert actions == ["preview.end", "preview.start"]


# --- Users ------------------------------------------------------------------


def test_last_admin_stays(admin):
    user = next(u for u in admin.get("/users")["items"] if u["id"] == admin.id)
    body = {k: user[k] for k in ("email", "display_name", "job_title", "attributes", "group_ids")}
    admin.put(f"/users/{user['id']}", {**body, "roles": ["Viewer"]}, 409, version=user["row_version"])
    admin.post(f"/users/{user['id']}/disable", status=409)


def test_disabled_user_is_signed_out_and_work_is_handed_over(admin):
    author = Person("Daniel Reed")
    assert admin.post(f"/users/{author.id}/disable")["owned_dashboards"] >= 3
    author.get("/me", status=401)
    target = next(u for u in admin.get("/users")["items"] if u["display_name"] == "Sam Okafor")
    assert admin.post(f"/users/{author.id}/handover", {"to_user_id": target["id"]})["dashboards"] >= 3
    admin.post(f"/users/{author.id}/enable")


def test_row_rule_needs_a_field_it_can_use(admin, viewer):
    sales = next(d for d in admin.get("/datasets")["items"] if d["label"] == "Monthly sales")
    rule = {"name": "By plant", "kind": "row", "subject_type": "user", "subject_id": viewer.id, "dataset_ids": [sales["id"]], "condition": {"term": "plant", "op": "in", "value": ["Plant A"]}}
    assert "no field for Plant" in admin.post("/policies", rule, 422)["detail"]
    admin.post("/policies", {**rule, "condition": {"term": "region", "op": "in", "value": ["Latin America"]}}, 201)
    rows = viewer.post("/queries", {"plan": {"measures": [{"term": "net_sales"}], "dimensions": ["region"]}})["rows"]
    assert [r["region"] for r in rows] == ["Latin America"]


# --- Evidence ---------------------------------------------------------------


def test_logs_cannot_be_changed_or_deleted_early(author, db: Session):
    author.post("/queries", {"plan": {"measures": [{"term": "good_units"}]}})
    for model in (AuditEvent, QueryLog):
        entry = db.scalar(select(model))
        with pytest.raises(DatabaseError, match="append-only"):
            db.execute(update(model).where(model.id == entry.id).values(user_name="someone else"))
        db.rollback()
        with pytest.raises(DatabaseError, match="append-only"):
            db.execute(delete(model).where(model.id == entry.id))
        db.rollback()


def test_retention_removes_only_expired_entries(db: Session):
    with session_scope() as session:
        session.add(QueryLog(at=utcnow() - timedelta(days=95), statement="old"))
        session.add(QueryLog(at=utcnow() - timedelta(days=85), statement="recent"))
        session.add(AuditEvent(at=utcnow() - timedelta(days=95), action="old"))
    jobs.HANDLERS["retention"]({})
    assert set(db.scalars(select(QueryLog.statement).where(QueryLog.statement.in_(["old", "recent"])))) == {"recent"}
    assert db.scalar(select(AuditEvent).where(AuditEvent.action == "old"))


def test_log_export_is_logged_and_paged(admin, auditor):
    first = auditor.get("/audit-events?limit=2")
    second = auditor.get(f"/audit-events?limit=2&cursor={first['next_cursor']}")
    assert not {e["id"] for e in first["items"]} & {e["id"] for e in second["items"]}
    body = auditor.call("GET", "/logs/audit/export?action=sign_in", status=200).text
    assert body.splitlines()[0].startswith("id,at,user_name,action")
    entry = auditor.get("/audit-events?action=log.export")["items"][0]
    assert entry["detail"]["filters"]["action"] == "sign_in"


def test_setting_changes_keep_old_and_new_values(admin):
    admin.call("PATCH", "/settings", {"fiscal_year_start_month": 4}, status=200)
    entry = admin.get("/audit-events?action=setting.update")["items"][0]
    assert entry["detail"] == {"old": 1, "new": 4}
    admin.call("PATCH", "/settings", {"fiscal_year_start_month": 13}, status=422)
    admin.call("PATCH", "/settings", {"fiscal_year_start_month": 1}, status=200)


# --- Connections ------------------------------------------------------------


def test_selection_hides_data_and_protects_published_dashboards(admin, author):
    lake = next(c for c in admin.get("/connections")["items"] if c["connector"] == "sample_lakehouse")
    path = f"/connections/{lake['id']}"
    assert [c["path"] for c in admin.get(f"{path}/browse")["items"]] == ["manufacturing", "commercial", "supply"]
    keep = [d["path"] for d in admin.get(f"{path}/datasets")["items"]]
    without = [p for p in keep if "stock" not in p]
    assert "Order fulfilment" in admin.put(f"{path}/selection", {"paths": without}, 409)["detail"]
    admin.call("DELETE", path, status=409)
    admin.post(f"{path}/test")
    admin.post(f"{path}/sync", status=202)


def test_wrong_details_are_explained_and_secrets_never_returned(admin, db):
    body = {"name": "Prod", "connector": "databricks", "config": {"host": "example.com", "warehouse_id": "1", "client_id": "2"}, "secret": "s3cret-value"}
    checks = admin.post("/connections/test", body)["checks"]
    assert checks[0]["status"] == "failed" and "adb-" in checks[0]["message"]
    admin.post("/connections", {**body, "secret": ""}, 422)
    assert "s3cret-value" not in json.dumps(admin.get("/audit-events?limit=200"))


def test_schema_changes_reach_owners(db: Session, work):
    with session_scope() as session:
        dataset = session.scalar(select(Dataset).where(Dataset.label == "Daily output"))
        session.add(Field(dataset_id=dataset.id, path="old_field", label="Old field", data_type="number"))
        session.scalar(select(Field).where(Field.dataset_id == dataset.id, Field.path == "scrapped_units")).data_type = "string"
        connection_id = dataset.connection_id
        jobs.enqueue(session, "sync", {"connection_id": connection_id})
    work()
    messages = list(db.scalars(select(SystemEvent.message).where(SystemEvent.area == "sync")))
    assert any("Old field in Daily output was removed" in m for m in messages)
    assert db.scalar(select(Notification).where(Notification.kind == "schema", Notification.title.contains("Scrapped units")))


def test_failing_source_opens_the_breaker():
    for _ in range(3):
        with pytest.raises(SourceUnavailable), breaker.guard("x"):
            raise SourceUnavailable("down")
    with pytest.raises(SourceUnavailable, match="try again within a minute"), breaker.guard("x"):
        pass
    breaker.reset("x")


# --- Jobs -------------------------------------------------------------------


def test_alerts_are_sent_once_for_each_change(db: Session, work):
    for _ in range(2):
        jobs.HANDLERS["alerts"]({})
    states = {s.indicator_key: s.status for s in db.scalars(select(AlertState))}
    assert states
    alerts = list(db.scalars(select(Notification).where(Notification.kind == "alert")))
    assert alerts
    assert len({(a.user_id, a.title) for a in alerts}) == len(alerts)


def test_a_failing_job_is_retried_and_then_kept(db: Session, monkeypatch):
    calls = []

    def broken(_):
        calls.append(1)
        raise RuntimeError("boom")

    monkeypatch.setitem(jobs.HANDLERS, "health", broken)
    with session_scope() as session:
        job_id = jobs.enqueue(session, "health").id
    for _ in range(4):
        with session_scope() as session:
            session.execute(update(Job).where(Job.id == job_id).values(run_after=utcnow()))
        jobs.run_job(job_id)
    assert len(calls) == 3
    assert db.get(Job, job_id).status == "dead"


def test_timetable_queues_each_run_once(db: Session):
    jobs.tick()
    first = db.scalar(select(text("count(*)")).select_from(Job))
    jobs.tick()
    assert db.scalar(select(text("count(*)")).select_from(Job)) == first


# --- Databricks, against recorded answers -----------------------------------


def fake_databricks(answers, seen):
    def handle(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if request.url.path == "/oidc/v1/token":
            return httpx.Response(200, json={"access_token": "token", "expires_in": 3600})
        return answers(request)

    databricks._tokens.clear()
    return databricks.DatabricksConnector({"host": HOST, "warehouse_id": "w1", "client_id": "c1"}, "s", httpx.MockTransport(handle))


def test_databricks_sends_named_parameters_and_reads_all_chunks():
    seen: list[httpx.Request] = []
    schema = {"schema": {"columns": [{"name": "plant", "type_name": "STRING"}, {"name": "units", "type_name": "DOUBLE"}]}}

    def answers(request):
        if request.method == "POST":
            return httpx.Response(200, json={"statement_id": "s1", "status": {"state": "RUNNING"}})
        if request.url.path.endswith("/chunks/1"):
            return httpx.Response(200, json={"data_array": [["Plant B", None]]})
        chunk = {"data_array": [["Plant A", "12.5"]], "next_chunk_internal_link": "/api/2.0/sql/statements/s1/result/chunks/1"}
        return httpx.Response(200, json={"statement_id": "s1", "status": {"state": "SUCCEEDED"}, "manifest": schema, "result": chunk})

    connector = fake_databricks(answers, seen)
    query = NativeQuery("sql", "SELECT plant FROM t WHERE plant = :p0", [("p0", "Plant A", "STRING")])
    rows = connector.execute(query, Limits(100, 10)).rows
    assert rows == [{"plant": "Plant A", "units": 12.5}, {"plant": "Plant B", "units": None}]
    sent = json.loads(next(r for r in seen if r.url.path.endswith("statements")).content)
    assert sent["parameters"] == [{"name": "p0", "value": "Plant A", "type": "STRING"}]
    assert sent["row_limit"] == 100
    assert sum(r.url.path == "/oidc/v1/token" for r in seen) == 1


def test_databricks_cancels_on_timeout_and_only_selects(monkeypatch):
    seen: list[httpx.Request] = []
    connector = fake_databricks(lambda r: httpx.Response(200, json={"statement_id": "s1", "status": {"state": "RUNNING"}}), seen)
    with pytest.raises(QueryTimeout):
        connector.execute(NativeQuery("sql", "SELECT 1", []), Limits(10, 0))
    assert seen[-1].url.path.endswith("/cancel")
    for statement in ("DROP TABLE x", "SELECT 1; DROP TABLE x"):
        with pytest.raises(SourceUnavailable):
            connector.execute(NativeQuery("sql", statement, []), Limits(10, 5))


def test_databricks_checks_name_the_step_that_failed():
    def answers(request):
        if "warehouses" in request.url.path:
            return httpx.Response(403, json={"message": "No CAN USE permission"})
        return httpx.Response(200, json={})

    checks = [c.as_dict() for c in fake_databricks(answers, []).test()]
    failed = next(c for c in checks if c["status"] == "failed")
    assert failed["name"] == "Permission"
    assert "CAN USE" in failed["next_step"]


def test_token_usage_can_be_filtered_and_is_closed_to_viewers(admin, auditor, viewer):
    viewer.get("/token-usage", status=403)
    data = admin.get("/token-usage?period=30&grain=day&slice=feature")
    assert data["totals"]["tokens"] > 0
    assert data["trend"] and data["breakdown"]
    feature = data["breakdown"][0]["name"]
    sliced = admin.get(f"/token-usage?period=30&grain=week&slice=model&feature={feature}")
    assert sliced["totals"]["calls"] <= data["totals"]["calls"]
    assert all(row["series"] for row in sliced["trend"])
    assert auditor.get("/token-usage?period=7")["totals"]["calls"] >= 0


def test_connection_secret_is_not_in_the_database(db: Session):
    from bihive.services.sources import save_secret

    connection = Connection(name="Atlas", connector="mongodb", config={"databases": "a"})
    db.add(connection)
    db.flush()
    save_secret(connection, "mongodb+srv://user:hunter2@cluster")
    db.flush()
    stored = str(db.execute(select(Connection.__table__).where(Connection.id == connection.id)).one())
    assert "hunter2" not in stored
    assert db.scalar(select(Setting).where(Setting.name == "secret")) is None
