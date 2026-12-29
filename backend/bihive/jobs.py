"""Background jobs. The job table is the record; Azure Service Bus only wakes a worker.

A job runs at most three times. After that it is marked dead and shown in the system log.
"""

import logging
import tempfile
import uuid
from collections.abc import Callable
from datetime import date, timedelta
from pathlib import Path

from sqlalchemy import delete, event, or_, select, update
from sqlalchemy.orm import Session

from .audit import audit, system_event
from .config import get_settings
from .context import correlation_id
from .db import SessionLocal, session_scope, utcnow
from .engine.execute import QueryContext, latest_complete, pick_target, run_plan, status_for
from .engine.plan import Filter, Measure, Period, QueryPlan
from .errors import AppError
from .format import format_date, format_value
from .models import (
    AiCall,
    AlertState,
    AlertSubscription,
    AuditEvent,
    Connection,
    Dashboard,
    Dataset,
    ExportJob,
    GlossaryTerm,
    IdempotencyKey,
    Indicator,
    Job,
    LoginAttempt,
    LoginSession,
    QueryLog,
    ReportRequest,
    Schedule,
    SystemEvent,
    UserAccount,
)
from .security.rbac import ADMIN, permissions_for
from .services.notify import notify, users_with_role
from .services.settings import all_settings, get_setting
from .storage import storage

log = logging.getLogger("bihive.jobs")
MAX_ATTEMPTS = 3
EXPORT_DAYS = 7


# --- Queue ------------------------------------------------------------------


def enqueue(db: Session, kind: str, payload: dict | None = None, *, job_id: str | None = None) -> Job:
    job = Job(kind=kind, payload=payload or {}, correlation_id=correlation_id.get())
    if job_id:
        job.id = job_id
    db.add(job)
    db.flush()
    db.info.setdefault("jobs", []).append(job.id)
    return job


@event.listens_for(SessionLocal, "after_commit")
def _announce(session):
    waiting = session.info.pop("jobs", [])
    if waiting and get_settings().service_bus_namespace:
        from .bus import send

        send(waiting)


def claim(job_id: str) -> bool:
    """Only one worker can move a job from queued to running."""
    with session_scope() as db:
        result = db.execute(
            update(Job)
            .where(Job.id == job_id, Job.status == "queued", Job.run_after <= utcnow())
            .values(status="running", started_at=utcnow(), attempts=Job.attempts + 1)
        )
        return result.rowcount == 1


def due_jobs(limit: int = 10) -> list[str]:
    with session_scope() as db:
        return list(db.scalars(select(Job.id).where(Job.status == "queued", Job.run_after <= utcnow()).order_by(Job.created_at).limit(limit)))


def run_job(job_id: str) -> None:
    if not claim(job_id):
        return
    with session_scope() as db:
        job = db.get(Job, job_id)
        kind, payload, attempts, correlation = job.kind, job.payload, job.attempts, job.correlation_id
    token = correlation_id.set(correlation or str(uuid.uuid4()))
    try:
        HANDLERS[kind](payload)
        _finish(job_id, "done")
    except Exception as error:
        detail = error.detail if isinstance(error, AppError) else "Something went wrong"
        final = attempts >= MAX_ATTEMPTS or (isinstance(error, AppError) and error.status < 500)
        if not isinstance(error, AppError):
            log.exception("Job %s failed", kind)
        with session_scope() as db:
            if final:
                system_event(db, "error", "job", f"{LABELS.get(kind, kind)} failed: {detail}", detail=repr(error), link="/logs?tab=system")
        if final:
            FAILURES.get(kind, lambda *_: None)(payload, detail)
            _finish(job_id, "dead", repr(error))
        else:
            _retry(job_id, attempts, repr(error))
    finally:
        correlation_id.reset(token)


def _finish(job_id: str, status: str, error: str = "") -> None:
    with session_scope() as db:
        db.execute(update(Job).where(Job.id == job_id).values(status=status, finished_at=utcnow(), error=error[:2000]))


def _retry(job_id: str, attempts: int, error: str) -> None:
    delay = 10 * 4 ** (attempts - 1)
    with session_scope() as db:
        db.execute(update(Job).where(Job.id == job_id).values(status="queued", run_after=utcnow() + timedelta(seconds=delay), error=error[:2000]))
    if get_settings().service_bus_namespace:
        from .bus import send

        send([job_id], delay)


# --- Handlers ---------------------------------------------------------------


def _sync(payload: dict) -> None:
    from .services.sources import sync_connection

    with session_scope() as db:
        connection = db.get(Connection, payload["connection_id"])
        if not connection:
            return
        try:
            sync_connection(db, connection)
        except AppError:
            db.commit()  # keep the failing status and the notice to the owner
            raise
        for dataset_id in db.scalars(select(Dataset.id).where(Dataset.connection_id == connection.id, Dataset.selected.is_(True))):
            enqueue(db, "profile", {"dataset_id": dataset_id})


def _profile(payload: dict) -> None:
    from .services.sources import profile_dataset

    with session_scope() as db:
        dataset = db.get(Dataset, payload["dataset_id"])
        if dataset and dataset.selected:
            profile_dataset(db, dataset)


def _health(payload: dict) -> None:
    from .services.sources import check_health

    with session_scope() as db:
        for connection in db.scalars(select(Connection)):
            check_health(db, connection)
            db.commit()


def _report(payload: dict) -> None:
    from .ai.adhoc import ReportForm, build_report
    from .services.content import standing_rules

    with session_scope() as db:
        request = db.get(ReportRequest, payload["report_id"])
        if not request or request.status == "cancelled":
            return
        request.status = "running"
        db.commit()
        user = db.get(UserAccount, request.user_id)
        db.info["user_id"] = user.id
        ctx = QueryContext(db, user, purpose="adhoc report")
        content = build_report(ctx, ReportForm.model_validate(request.form), standing_rules(db, user)["currency"])
        db.refresh(request)
        if request.status == "cancelled":
            return
        request.content, request.status, request.message, request.finished_at = content, "ready", "", utcnow()
        notify(db, [user.id], "report", f"Your report is ready: {request.title}", "", f"/reports/{request.id}")


def _report_failed(payload: dict, detail: str) -> None:
    with session_scope() as db:
        request = db.get(ReportRequest, payload["report_id"])
        if request and request.status != "cancelled":
            request.status, request.message, request.finished_at = "failed", detail, utcnow()
            notify(db, [request.user_id], "report", f"Your report could not be made: {request.title}", detail, f"/reports/{request.id}")


def _export(payload: dict) -> None:
    from .exports.build import collect, file_name, write

    with session_scope() as db:
        job = db.get(ExportJob, payload["export_id"])
        if not job or job.status not in ("queued", "running"):
            return
        job.status = "running"
        db.commit()
        user = db.get(UserAccount, job.user_id)
        data = collect(db, job, user)
        with tempfile.TemporaryDirectory() as folder:
            target = Path(folder) / "export"
            write(data, job.format, target)
            job.storage_key = f"{user.id}/{job.id}.{job.format}"
            job.size_bytes = target.stat().st_size
            storage().put(job.storage_key, target)
        job.file_name, job.truncated = file_name(data, job.format), data.truncated
        job.status, job.expires_at = "ready", utcnow() + timedelta(days=EXPORT_DAYS)
        note = "The row limit was reached, so the file is not complete." if data.truncated else ""
        notify(db, [user.id], "export", f"Your file is ready: {job.title}", note, "/downloads", email=bool(job.snapshot.get("email")))
        audit(
            db, "export.create", user=user, object_type="export", object_id=job.id, object_name=job.title,
            detail={"format": job.format, "sensitivity": data.label, "size_bytes": job.size_bytes, "truncated": data.truncated},
        )  # fmt: skip


def _export_failed(payload: dict, detail: str) -> None:
    with session_scope() as db:
        job = db.get(ExportJob, payload["export_id"])
        if job:
            job.status, job.message = "failed", detail
            notify(db, [job.user_id], "export", f"Your file could not be made: {job.title}", detail, "/downloads")
            audit(db, "export.create", user=db.get(UserAccount, job.user_id), object_type="export", object_id=job.id, object_name=job.title, result="failure", detail={"reason": detail})


def _alerts(payload: dict) -> None:
    """Judges the last complete period. People with different data access are judged separately."""
    with session_scope() as db:
        indicators = [i for i in db.scalars(select(Indicator).where(Indicator.state == "approved")) if i.targets]
        for indicator in indicators:
            muted, people = {}, {indicator.owner_id, indicator.escalation_contact_id if indicator.kind == "KRI" else None}
            for row in db.scalars(select(AlertSubscription).where(AlertSubscription.indicator_key == indicator.key)):
                people.add(row.user_id)
                muted[row.user_id] = row.muted_until
            groups: dict[str, tuple[QueryContext, list[UserAccount]]] = {}
            for user in db.scalars(select(UserAccount).where(UserAccount.id.in_({p for p in people if p}), UserAccount.disabled.is_(False))):
                if "dashboards.view" not in permissions_for({r.role_name for r in user.roles}):
                    continue
                ctx = QueryContext(db, user, purpose="alert")
                groups.setdefault(ctx.policy.signature, (ctx, []))[1].append(user)
            for signature, (ctx, users) in groups.items():
                try:
                    _judge(db, indicator, ctx, signature, users, muted)
                except AppError as error:
                    system_event(db, "warning", "alerts", f"{indicator.name} could not be checked: {error.detail}", link=f"/indicators/{indicator.key}")
            db.commit()


def _judge(db: Session, indicator: Indicator, ctx: QueryContext, signature: str, users, muted: dict) -> None:
    scopes = {(t.dimension, t.dimension_value) for t in indicator.targets}
    for dimension, value in scopes:
        if dimension:
            plan = QueryPlan(
                measures=[Measure(indicator=indicator.slug)], dimensions=[indicator.grain], period=Period(last=3, unit=indicator.grain),
                filters=[Filter(term=dimension, op="eq", value=value)],
            )  # fmt: skip
            rows = [r for r in run_plan(ctx, plan)["rows"] if r[indicator.grain] < ctx.today.isoformat()[:8] + "01"]
        else:
            rows = latest_complete(ctx, indicator, 2)["rows"]
        if not rows or rows[-1][indicator.slug] is None:
            continue
        period, number = rows[-1][indicator.grain], rows[-1][indicator.slug]
        target = pick_target(indicator, date.fromisoformat(period), {dimension: value} if dimension else {})
        status = status_for(number, target, indicator.direction)
        if status == "none":
            continue
        scope = f"{signature[:40]}|{dimension or ''}={value or ''}"
        state = db.scalar(select(AlertState).where(AlertState.indicator_key == indicator.key, AlertState.scope == scope))
        before = state.status if state else "on_target"
        if not state:
            state = AlertState(indicator_key=indicator.key, scope=scope, status=status)
            db.add(state)
        state.status, state.value, state.period = status, number, period
        if status == before:
            continue
        state.changed_at = utcnow()
        currency = get_setting(db, "currency")
        words = {"on_target": "is back on target", "watch": "is on watch", "critical": "is critical"}
        name = f"{indicator.name}, {value}" if value else indicator.name
        body = (
            f"{format_value(number, indicator.unit, currency)} in {format_date(period, indicator.grain)}. "
            f"Target {format_value(target.target, indicator.unit, currency)}, critical limit {format_value(target.critical, indicator.unit, currency)}."
        )
        now = utcnow()
        awake = [u.id for u in users if not (muted.get(u.id) and muted[u.id] > now)]
        if status != "critical" and indicator.escalation_contact_id not in (indicator.owner_id, *muted):
            awake = [u for u in awake if u != indicator.escalation_contact_id]
        notify(db, awake, "alert", f"{name} {words[status]}", body, f"/indicators/{indicator.key}", email=True)


def _deliver(payload: dict) -> None:
    """Makes one file for each recipient with that person's own access."""
    from .exports.build import ensure_can_export, pin_versions
    from .services.content import can_view, published_content, standing_rules

    with session_scope() as db:
        schedule = db.get(Schedule, payload["schedule_id"])
        if not schedule or not schedule.enabled:
            return
        source = db.get(ReportRequest if schedule.object_type == "report" else Dashboard, schedule.object_id)
        content = None
        if schedule.object_type == "report" and source:
            content = source.content
        elif source:
            content = published_content(db, source)
        if not content:
            schedule.last_result = "The report or dashboard is no longer available"
            notify(db, [schedule.owner_id], "schedule", f"{schedule.name} was not delivered", schedule.last_result, "/reports?tab=schedules")
            return
        sent, skipped = 0, []
        for user in db.scalars(select(UserAccount).where(UserAccount.id.in_(schedule.recipient_ids))):
            try:
                ensure_can_export(all_settings(db), {r.role_name for r in user.roles})
                if user.disabled or (schedule.object_type == "dashboard" and not can_view(db, user, source)):
                    raise AppError("no access")
                tiles = pin_versions(_with_filters(content), QueryContext(db, user))
            except AppError:
                skipped.append(user.display_name)
                continue
            snapshot = {"tiles": tiles, "filters": [], "currency": standing_rules(db, user)["currency"], "paper": "Letter", "email": True}
            job = ExportJob(user_id=user.id, title=schedule.name, format=schedule.format, snapshot=snapshot)
            db.add(job)
            db.flush()
            enqueue(db, "export", {"export_id": job.id})
            sent += 1
        schedule.last_run_at = utcnow()
        schedule.last_result = f"Prepared for {sent} people" + (f". Not sent to {', '.join(skipped)}: no access" if skipped else "")
        if skipped:
            notify(db, [schedule.owner_id], "schedule", f"{schedule.name} did not reach everyone", schedule.last_result, "/reports?tab=schedules")


def _with_filters(content: dict) -> list[dict]:
    """Applies the default filters of a published dashboard, as a person sees them on opening it."""
    filters = content.get("filters") or {}
    extra = [{"term": t, "op": "in", "value": v, "optional": True} for t, v in (filters.get("defaults") or {}).items() if v]
    tiles = []
    for item in content["tiles"]:
        plan = item.get("plan")
        if plan:
            plan = {**plan, "filters": [*(plan.get("filters") or []), *extra]}
            if plan.get("period") and filters.get("period"):
                plan["period"] = filters["period"]
        tiles.append({**item, "plan": plan})
    return tiles


def _refresh_board(payload: dict) -> None:
    with session_scope() as db:
        board = db.get(Dashboard, payload["dashboard_id"])
        if not board:
            return
        ctx = QueryContext(db, db.get(UserAccount, board.owner_id), purpose="scheduled refresh", refresh=True)
        for item in board.tiles:
            if item.plan:
                try:
                    run_plan(ctx, QueryPlan.model_validate(item.plan))
                except AppError as error:
                    system_event(db, "warning", "refresh", f"{board.name}, {item.title}: {error.detail}", link=f"/dashboards/{board.id}")
        board.last_refresh_at = utcnow()


def _reembed(payload: dict) -> None:
    from .ai.embeddings import embed

    with session_scope() as db:
        for term in db.scalars(select(GlossaryTerm)):
            term.embedding = embed(" ".join([term.name, *(term.synonyms or []), term.definition]))


def _retention(payload: dict) -> None:
    """Removes expired log entries and files. The database refuses to delete entries that are not expired."""
    now = utcnow()
    with session_scope() as db:
        settings, removed = all_settings(db), {}
        audit_limit, system_limit = now - timedelta(days=settings["audit_days"]), now - timedelta(days=settings["system_days"])
        for model, limit in ((AuditEvent, audit_limit), (AiCall, audit_limit), (QueryLog, system_limit), (SystemEvent, system_limit)):
            removed[model.__tablename__] = db.execute(delete(model).where(model.at < limit)).rowcount
        audit(db, "retention.run", user_name="system", detail={"removed": removed})
    with session_scope() as db:
        for job in db.scalars(select(ExportJob).where(ExportJob.status == "ready", ExportJob.expires_at < now)):
            storage().delete(job.storage_key)
            job.status, job.storage_key = "expired", ""
        db.execute(delete(LoginAttempt).where(LoginAttempt.at < now - timedelta(days=1)))
        db.execute(delete(LoginSession).where(LoginSession.last_seen_at < now - timedelta(days=1)))
        db.execute(delete(IdempotencyKey).where(IdempotencyKey.created_at < now - timedelta(days=1)))
        db.execute(delete(Job).where(Job.status == "done", Job.finished_at < now - timedelta(days=7)))
        soon = now + timedelta(days=30)
        for connection in db.scalars(select(Connection).where(Connection.secret_expires_at < soon)):
            notify(
                db, {connection.owner_id, *users_with_role(db, ADMIN)}, "connection", f"The secret for {connection.name} expires soon",
                f"Replace it before {format_date(connection.secret_expires_at.date().isoformat())}.", f"/connections/{connection.id}", email=True,
            )  # fmt: skip


def _audit_copy(payload: dict) -> None:
    """Copies the previous day's audit entries to immutable storage."""
    import json

    end = utcnow().replace(hour=0, minute=0, second=0, microsecond=0)
    start = end - timedelta(days=1)
    names = [c.name for c in AuditEvent.__table__.columns]
    with session_scope() as db, tempfile.TemporaryDirectory() as folder:
        target = Path(folder) / "audit.jsonl"
        with target.open("w", encoding="utf-8") as handle:
            for row in db.scalars(select(AuditEvent).where(AuditEvent.at >= start, AuditEvent.at < end).order_by(AuditEvent.at)):
                handle.write(json.dumps({n: getattr(row, n) for n in names}, default=str) + "\n")
        storage("audit").put(f"{start:%Y/%m/%d}.jsonl", target)


HANDLERS: dict[str, Callable[[dict], None]] = {
    "sync": _sync, "profile": _profile, "health": _health, "report": _report, "export": _export, "alerts": _alerts,
    "deliver": _deliver, "refresh": _refresh_board, "reembed": _reembed, "retention": _retention, "audit_copy": _audit_copy,
}  # fmt: skip
FAILURES = {"report": _report_failed, "export": _export_failed}
LABELS = {
    "sync": "Metadata sync", "profile": "Data profiling", "health": "Connection check", "report": "Ad hoc report", "export": "Export",
    "alerts": "Alert check", "deliver": "Scheduled delivery", "refresh": "Dashboard refresh", "retention": "Log retention",
}  # fmt: skip


# --- Timetable --------------------------------------------------------------


def tick() -> None:
    """Queues periodic work. Fixed job IDs make sure several workers queue each run only once."""
    from .services.schedules import next_run

    now = utcnow()
    slots = {
        "health": now.strftime("%Y%m%d%H") + str(now.minute // 5),
        "alerts": now.strftime("%Y%m%d%H"),
        "retention": now.strftime("%Y%m%d"),
        "audit_copy": now.strftime("%Y%m%d"),
    }
    for kind, slot in slots.items():
        _once(kind, {}, f"{kind}-{slot}")
    with session_scope() as db:
        # A worker that died leaves its job in "running". After 30 minutes the job is offered again.
        db.execute(update(Job).where(Job.status == "running", Job.started_at < now - timedelta(minutes=30)).values(status="queued"))
    with session_scope() as db:
        for connection in db.scalars(select(Connection)):
            due = (connection.last_sync_at or connection.created_at) + timedelta(hours=connection.sync_every_hours)
            if connection.last_sync_at and due <= now:
                _once("sync", {"connection_id": connection.id}, f"sync-{connection.id}-{due.isoformat()}")
        for schedule in db.scalars(select(Schedule).where(Schedule.enabled.is_(True), Schedule.next_run_at <= now)):
            _once("deliver", {"schedule_id": schedule.id}, f"deliver-{schedule.id}-{schedule.next_run_at.isoformat()}")
            schedule.next_run_at = next_run(schedule, now)
        boards = select(Dashboard).where(Dashboard.refresh_every_hours.is_not(None), or_(Dashboard.last_refresh_at.is_(None), Dashboard.last_refresh_at < now))
        for board in db.scalars(boards):
            due = (board.last_refresh_at or board.created_at) + timedelta(hours=board.refresh_every_hours)
            if due <= now:
                _once("refresh", {"dashboard_id": board.id}, f"refresh-{board.id}-{due.isoformat()}")


def _once(kind: str, payload: dict, name: str) -> None:
    from sqlalchemy.exc import IntegrityError

    job_id = str(uuid.uuid5(uuid.NAMESPACE_URL, name))
    try:
        with session_scope() as db:
            if not db.get(Job, job_id):
                enqueue(db, kind, payload, job_id=job_id)
    except IntegrityError:
        return
