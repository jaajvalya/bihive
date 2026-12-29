"""Metadata database. Business data stays at the source and is never stored here."""

from datetime import datetime

from sqlalchemy import Boolean, Float, ForeignKey, Index, Integer, String, Text, UniqueConstraint, Uuid
from sqlalchemy.orm import Mapped, mapped_column, relationship

from .db import Base, Embedding, IdMixin, TrackedMixin, utcnow


def fk(target: str, nullable: bool = False, ondelete: str | None = "CASCADE"):
    return mapped_column(Uuid(as_uuid=False), ForeignKey(target, ondelete=ondelete), nullable=nullable, index=True)


# --- Access -----------------------------------------------------------------


class Role(Base):
    __tablename__ = "role"
    name: Mapped[str] = mapped_column(String(40), primary_key=True)
    description: Mapped[str] = mapped_column(Text, default="")


class UserAccount(TrackedMixin, Base):
    __tablename__ = "user_account"
    email: Mapped[str] = mapped_column(String(320), unique=True)
    display_name: Mapped[str] = mapped_column(String(200))
    entra_object_id: Mapped[str | None] = mapped_column(String(64), unique=True)
    job_title: Mapped[str] = mapped_column(String(200), default="")
    attributes: Mapped[dict] = mapped_column(default=dict)
    disabled: Mapped[bool] = mapped_column(Boolean, default=False)
    last_sign_in_at: Mapped[datetime | None]
    local_enabled: Mapped[bool] = mapped_column(Boolean, default=False)
    password_hash: Mapped[str | None] = mapped_column(String(200))
    totp_secret_ref: Mapped[str | None] = mapped_column(String(200))
    totp_confirmed: Mapped[bool] = mapped_column(Boolean, default=False)
    totp_last_step: Mapped[int] = mapped_column(Integer, default=0)
    locked_until: Mapped[datetime | None]
    roles: Mapped[list["UserRole"]] = relationship(cascade="all, delete-orphan", lazy="selectin")


class UserRole(Base):
    __tablename__ = "user_role"
    user_id: Mapped[str] = mapped_column(
        Uuid(as_uuid=False), ForeignKey("user_account.id", ondelete="CASCADE"), primary_key=True
    )
    role_name: Mapped[str] = mapped_column(String(40), ForeignKey("role.name"), primary_key=True)
    # "direct", or "entra" when the role came from a mapped Entra group.
    origin: Mapped[str] = mapped_column(String(20), default="direct")


class UserGroup(TrackedMixin, Base):
    __tablename__ = "user_group"
    name: Mapped[str] = mapped_column(String(200), unique=True)
    description: Mapped[str] = mapped_column(Text, default="")
    entra_group_id: Mapped[str | None] = mapped_column(String(64), unique=True)
    mapped_role: Mapped[str | None] = mapped_column(String(40), ForeignKey("role.name"))


class GroupMember(Base):
    __tablename__ = "group_member"
    group_id: Mapped[str] = mapped_column(
        Uuid(as_uuid=False), ForeignKey("user_group.id", ondelete="CASCADE"), primary_key=True
    )
    user_id: Mapped[str] = mapped_column(
        Uuid(as_uuid=False), ForeignKey("user_account.id", ondelete="CASCADE"), primary_key=True, index=True
    )


class AccessPolicy(TrackedMixin, Base):
    """kind: row (limit rows), mask (hide fields) or unmask (approved access to personal data)."""

    __tablename__ = "access_policy"
    name: Mapped[str] = mapped_column(String(200))
    kind: Mapped[str] = mapped_column(String(10))
    subject_type: Mapped[str] = mapped_column(String(10))  # everyone, user, group
    subject_id: Mapped[str | None] = mapped_column(String(36))
    dataset_ids: Mapped[list] = mapped_column(default=list)
    condition: Mapped[dict | None]  # {"term", "op", "value" | "attribute"}
    field_ids: Mapped[list] = mapped_column(default=list)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)


class LoginSession(IdMixin, Base):
    __tablename__ = "login_session"
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    csrf_token: Mapped[str] = mapped_column(String(64))
    user_id: Mapped[str] = fk("user_account.id")
    preview_user_id: Mapped[str | None] = mapped_column(String(36))
    method: Mapped[str] = mapped_column(String(20))
    ip: Mapped[str] = mapped_column(String(64), default="")
    created_at: Mapped[datetime] = mapped_column(default=utcnow)
    last_seen_at: Mapped[datetime] = mapped_column(default=utcnow)


class LoginAttempt(IdMixin, Base):
    __tablename__ = "login_attempt"
    email: Mapped[str] = mapped_column(String(320), index=True)
    at: Mapped[datetime] = mapped_column(default=utcnow)
    succeeded: Mapped[bool] = mapped_column(Boolean)


# --- Sources ----------------------------------------------------------------


class Connection(TrackedMixin, Base):
    __tablename__ = "connection"
    name: Mapped[str] = mapped_column(String(200), unique=True)
    connector: Mapped[str] = mapped_column(String(40))
    config: Mapped[dict] = mapped_column(default=dict)
    secret_ref: Mapped[str | None] = mapped_column(String(200))
    secret_expires_at: Mapped[datetime | None]
    owner_id: Mapped[str | None] = fk("user_account.id", nullable=True, ondelete="SET NULL")
    status: Mapped[str] = mapped_column(String(20), default="new")  # new, active, failing
    status_message: Mapped[str] = mapped_column(Text, default="")
    checked_at: Mapped[datetime | None]
    last_sync_at: Mapped[datetime | None]
    sync_every_hours: Mapped[int] = mapped_column(Integer, default=24)


class Dataset(TrackedMixin, Base):
    __tablename__ = "dataset"
    __table_args__ = (UniqueConstraint("connection_id", "path"),)
    connection_id: Mapped[str] = fk("connection.id")
    path: Mapped[str] = mapped_column(String(500))
    label: Mapped[str] = mapped_column(String(300))
    kind: Mapped[str] = mapped_column(String(20))
    description: Mapped[str] = mapped_column(Text, default="")
    selected: Mapped[bool] = mapped_column(Boolean, default=False)
    time_field_path: Mapped[str | None] = mapped_column(String(500))
    sensitivity: Mapped[str] = mapped_column(String(20), default="internal")
    export_allowed: Mapped[bool] = mapped_column(Boolean, default=True)
    expected_refresh_hours: Mapped[int] = mapped_column(Integer, default=24)
    last_refresh_at: Mapped[datetime | None]
    profile: Mapped[dict | None]
    profiled_at: Mapped[datetime | None]
    manual: Mapped[list] = mapped_column(default=list)
    fields: Mapped[list["Field"]] = relationship(cascade="all, delete-orphan", order_by="Field.position")


class Field(TrackedMixin, Base):
    __tablename__ = "field"
    __table_args__ = (UniqueConstraint("dataset_id", "path"),)
    dataset_id: Mapped[str] = fk("dataset.id")
    path: Mapped[str] = mapped_column(String(500))
    label: Mapped[str] = mapped_column(String(300))
    data_type: Mapped[str] = mapped_column(String(20))
    source_type: Mapped[str] = mapped_column(String(100), default="")
    position: Mapped[int] = mapped_column(Integer, default=0)
    description: Mapped[str] = mapped_column(Text, default="")
    unit: Mapped[str] = mapped_column(String(40), default="")
    valid_values: Mapped[list] = mapped_column(default=list)
    sensitivity: Mapped[str] = mapped_column(String(20), default="internal")
    removed: Mapped[bool] = mapped_column(Boolean, default=False)
    profile: Mapped[dict | None]
    # Attributes a steward changed by hand. Metadata sync never overwrites them.
    manual: Mapped[list] = mapped_column(default=list)


class DatasetJoin(TrackedMixin, Base):
    __tablename__ = "dataset_join"
    left_dataset_id: Mapped[str] = fk("dataset.id")
    right_dataset_id: Mapped[str] = fk("dataset.id")
    keys: Mapped[list] = mapped_column(default=list)  # [[left path, right path], ...]
    cardinality: Mapped[str] = mapped_column(String(20), default="many_to_one")


# --- Meaning ----------------------------------------------------------------


class GlossaryTerm(TrackedMixin, Base):
    """One row for each version. `key` stays the same across versions."""

    __tablename__ = "glossary_term"
    __table_args__ = (UniqueConstraint("key", "version"), Index("ix_term_slug_state", "slug", "state"))
    key: Mapped[str] = mapped_column(String(36), index=True)
    version: Mapped[int] = mapped_column(Integer, default=1)
    state: Mapped[str] = mapped_column(String(20), default="draft")
    name: Mapped[str] = mapped_column(String(200))
    slug: Mapped[str] = mapped_column(String(200))
    kind: Mapped[str] = mapped_column(String(20), default="measure")  # measure, dimension
    definition: Mapped[str] = mapped_column(Text)
    domain: Mapped[str] = mapped_column(String(100))
    owner_id: Mapped[str | None] = fk("user_account.id", nullable=True, ondelete="SET NULL")
    synonyms: Mapped[list] = mapped_column(default=list)
    examples: Mapped[str] = mapped_column(Text, default="")
    aggregation: Mapped[str | None] = mapped_column(String(20))
    unit: Mapped[str] = mapped_column(String(40), default="")
    parent_slug: Mapped[str | None] = mapped_column(String(200))
    source: Mapped[str] = mapped_column(String(20), default="manual")
    confidence: Mapped[float | None] = mapped_column(Float)
    # Last person who changed the content. Together with the author, they cannot approve it.
    edited_by: Mapped[str | None] = mapped_column(String(36))
    approved_by: Mapped[str | None] = mapped_column(String(36))
    approved_at: Mapped[datetime | None]
    embedding: Mapped[list | None] = mapped_column(Embedding)
    mappings: Mapped[list["TermMapping"]] = relationship(cascade="all, delete-orphan", lazy="selectin")


class TermMapping(IdMixin, Base):
    __tablename__ = "term_mapping"
    __table_args__ = (UniqueConstraint("term_id", "field_id"),)
    term_id: Mapped[str] = fk("glossary_term.id")
    field_id: Mapped[str] = fk("field.id")
    preferred: Mapped[bool] = mapped_column(Boolean, default=False)


class Indicator(TrackedMixin, Base):
    """A KPI or KRI. One row for each version."""

    __tablename__ = "indicator"
    __table_args__ = (UniqueConstraint("key", "version"), Index("ix_indicator_slug_state", "slug", "state"))
    key: Mapped[str] = mapped_column(String(36), index=True)
    version: Mapped[int] = mapped_column(Integer, default=1)
    state: Mapped[str] = mapped_column(String(20), default="draft")
    kind: Mapped[str] = mapped_column(String(5))
    name: Mapped[str] = mapped_column(String(200))
    slug: Mapped[str] = mapped_column(String(200))
    description: Mapped[str] = mapped_column(Text, default="")
    domain: Mapped[str] = mapped_column(String(100), default="")
    formula: Mapped[str] = mapped_column(Text)
    unit: Mapped[str] = mapped_column(String(40))
    direction: Mapped[str] = mapped_column(String(10))  # higher, lower
    grain: Mapped[str] = mapped_column(String(10), default="month")
    breakdowns: Mapped[list] = mapped_column(default=list)
    owner_id: Mapped[str | None] = fk("user_account.id", nullable=True, ondelete="SET NULL")
    risk_category: Mapped[str] = mapped_column(String(100), default="")
    risk_appetite: Mapped[str] = mapped_column(Text, default="")
    escalation_contact_id: Mapped[str | None] = mapped_column(String(36))
    linked_kpis: Mapped[list] = mapped_column(default=list)
    edited_by: Mapped[str | None] = mapped_column(String(36))
    approved_by: Mapped[str | None] = mapped_column(String(36))
    approved_at: Mapped[datetime | None]
    targets: Mapped[list["IndicatorTarget"]] = relationship(cascade="all, delete-orphan", lazy="selectin")


class IndicatorTarget(IdMixin, Base):
    """Two limits split the number line into three bands, so bands cannot overlap or leave gaps."""

    __tablename__ = "indicator_target"
    indicator_id: Mapped[str] = fk("indicator.id")
    target: Mapped[float] = mapped_column(Float)
    critical: Mapped[float] = mapped_column(Float)
    dimension: Mapped[str | None] = mapped_column(String(200))
    dimension_value: Mapped[str | None] = mapped_column(String(300))
    valid_from: Mapped[str | None] = mapped_column(String(10))
    valid_to: Mapped[str | None] = mapped_column(String(10))


class Approval(TrackedMixin, Base):
    __tablename__ = "approval"
    object_type: Mapped[str] = mapped_column(String(20))  # term, indicator
    object_id: Mapped[str] = mapped_column(String(36), index=True)
    title: Mapped[str] = mapped_column(String(300))
    requested_by: Mapped[str] = mapped_column(String(36))
    status: Mapped[str] = mapped_column(String(20), default="pending")
    decided_by: Mapped[str | None] = mapped_column(String(36))
    decided_at: Mapped[datetime | None]
    note: Mapped[str] = mapped_column(Text, default="")


# --- Content ----------------------------------------------------------------


class Dashboard(TrackedMixin, Base):
    __tablename__ = "dashboard"
    name: Mapped[str] = mapped_column(String(200))
    description: Mapped[str] = mapped_column(Text, default="")
    domain: Mapped[str] = mapped_column(String(100), default="")
    owner_id: Mapped[str | None] = fk("user_account.id", nullable=True, ondelete="SET NULL")
    filters: Mapped[dict] = mapped_column(default=dict)  # {"terms": [...], "defaults": {...}, "period": {...}}
    published_version: Mapped[int | None] = mapped_column(Integer)
    origin: Mapped[str] = mapped_column(String(20), default="manual")
    refresh_every_hours: Mapped[int | None] = mapped_column(Integer)
    last_refresh_at: Mapped[datetime | None]
    tiles: Mapped[list["Tile"]] = relationship(cascade="all, delete-orphan", order_by="Tile.y, Tile.x")


class Tile(TrackedMixin, Base):
    __tablename__ = "tile"
    dashboard_id: Mapped[str] = fk("dashboard.id")
    title: Mapped[str] = mapped_column(String(300))
    chart: Mapped[str] = mapped_column(String(20))
    plan: Mapped[dict | None]
    options: Mapped[dict] = mapped_column(default=dict)
    x: Mapped[int] = mapped_column(Integer, default=0)
    y: Mapped[int] = mapped_column(Integer, default=0)
    w: Mapped[int] = mapped_column(Integer, default=6)
    h: Mapped[int] = mapped_column(Integer, default=4)


class DashboardVersion(TrackedMixin, Base):
    __tablename__ = "dashboard_version"
    __table_args__ = (UniqueConstraint("dashboard_id", "version"),)
    dashboard_id: Mapped[str] = fk("dashboard.id")
    version: Mapped[int] = mapped_column(Integer)
    content: Mapped[dict]


class DashboardShare(IdMixin, Base):
    __tablename__ = "dashboard_share"
    __table_args__ = (UniqueConstraint("dashboard_id", "subject_type", "subject_id"),)
    dashboard_id: Mapped[str] = fk("dashboard.id")
    subject_type: Mapped[str] = mapped_column(String(10))  # everyone, user, group
    subject_id: Mapped[str] = mapped_column(String(36), default="")


class Favourite(Base):
    __tablename__ = "favourite"
    user_id: Mapped[str] = mapped_column(
        Uuid(as_uuid=False), ForeignKey("user_account.id", ondelete="CASCADE"), primary_key=True
    )
    dashboard_id: Mapped[str] = mapped_column(
        Uuid(as_uuid=False), ForeignKey("dashboard.id", ondelete="CASCADE"), primary_key=True
    )


class SavedView(TrackedMixin, Base):
    __tablename__ = "saved_view"
    user_id: Mapped[str] = fk("user_account.id")
    dashboard_id: Mapped[str] = fk("dashboard.id")
    name: Mapped[str] = mapped_column(String(200))
    state: Mapped[dict]


class Recommendation(TrackedMixin, Base):
    __tablename__ = "recommendation"
    user_id: Mapped[str] = fk("user_account.id")
    dataset_id: Mapped[str] = fk("dataset.id")
    title: Mapped[str] = mapped_column(String(300))
    question: Mapped[str] = mapped_column(Text)
    reason: Mapped[str] = mapped_column(Text)
    content: Mapped[dict]  # {"tiles": [...], "measures": [...], "warnings": [...]}
    score: Mapped[float] = mapped_column(Float, default=0)
    engine: Mapped[str] = mapped_column(String(80), default="")
    status: Mapped[str] = mapped_column(String(20), default="offered")
    dismiss_reason: Mapped[str] = mapped_column(Text, default="")
    dashboard_id: Mapped[str | None] = mapped_column(String(36))


class ReportRequest(TrackedMixin, Base):
    __tablename__ = "report_request"
    user_id: Mapped[str] = fk("user_account.id")
    title: Mapped[str] = mapped_column(String(300))
    text: Mapped[str] = mapped_column(Text, default="")
    form: Mapped[dict]
    status: Mapped[str] = mapped_column(String(20), default="queued")
    message: Mapped[str] = mapped_column(Text, default="")
    # Tiles, summary and pinned definition versions. Rows are re-read under the viewer's own access.
    content: Mapped[dict | None]
    saved: Mapped[bool] = mapped_column(Boolean, default=False)
    finished_at: Mapped[datetime | None]


class Schedule(TrackedMixin, Base):
    __tablename__ = "schedule"
    owner_id: Mapped[str] = fk("user_account.id")
    name: Mapped[str] = mapped_column(String(300))
    object_type: Mapped[str] = mapped_column(String(20))  # report, dashboard
    object_id: Mapped[str] = mapped_column(String(36))
    frequency: Mapped[str] = mapped_column(String(10))  # daily, weekly, monthly
    at_time: Mapped[str] = mapped_column(String(5), default="07:00")
    weekday: Mapped[int] = mapped_column(Integer, default=0)
    day_of_month: Mapped[int] = mapped_column(Integer, default=1)
    timezone: Mapped[str] = mapped_column(String(60), default="UTC")
    format: Mapped[str] = mapped_column(String(5), default="pdf")
    recipient_ids: Mapped[list] = mapped_column(default=list)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    next_run_at: Mapped[datetime | None]
    last_run_at: Mapped[datetime | None]
    last_result: Mapped[str] = mapped_column(Text, default="")


class Instruction(TrackedMixin, Base):
    __tablename__ = "instruction"
    user_id: Mapped[str] = fk("user_account.id")
    text: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(20), default="proposed")
    changes: Mapped[list] = mapped_column(default=list)
    questions: Mapped[list] = mapped_column(default=list)
    undo_log: Mapped[list] = mapped_column(default=list)
    engine: Mapped[str] = mapped_column(String(80), default="")
    message: Mapped[str] = mapped_column(Text, default="")


class StandingInstruction(TrackedMixin, Base):
    __tablename__ = "standing_instruction"
    __table_args__ = (UniqueConstraint("scope", "user_id", "rule"),)
    scope: Mapped[str] = mapped_column(String(15))  # organisation, personal
    user_id: Mapped[str] = mapped_column(String(36), default="")
    rule: Mapped[str] = mapped_column(String(40))
    value: Mapped[str] = mapped_column(String(200))


class ExportJob(TrackedMixin, Base):
    __tablename__ = "export_job"
    user_id: Mapped[str] = fk("user_account.id")
    title: Mapped[str] = mapped_column(String(300))
    format: Mapped[str] = mapped_column(String(5))
    snapshot: Mapped[dict]
    status: Mapped[str] = mapped_column(String(20), default="queued")
    message: Mapped[str] = mapped_column(Text, default="")
    file_name: Mapped[str] = mapped_column(String(300), default="")
    storage_key: Mapped[str] = mapped_column(String(300), default="")
    size_bytes: Mapped[int] = mapped_column(Integer, default=0)
    truncated: Mapped[bool] = mapped_column(Boolean, default=False)
    expires_at: Mapped[datetime | None]


class Notification(IdMixin, Base):
    __tablename__ = "notification"
    user_id: Mapped[str] = fk("user_account.id")
    kind: Mapped[str] = mapped_column(String(30))
    title: Mapped[str] = mapped_column(String(300))
    body: Mapped[str] = mapped_column(Text, default="")
    link: Mapped[str] = mapped_column(String(500), default="")
    created_at: Mapped[datetime] = mapped_column(default=utcnow)
    read_at: Mapped[datetime | None]


class AlertState(IdMixin, Base):
    __tablename__ = "alert_state"
    __table_args__ = (UniqueConstraint("indicator_key", "scope"),)
    indicator_key: Mapped[str] = mapped_column(String(36))
    scope: Mapped[str] = mapped_column(String(300), default="")
    status: Mapped[str] = mapped_column(String(10))
    value: Mapped[float | None] = mapped_column(Float)
    period: Mapped[str] = mapped_column(String(20), default="")
    changed_at: Mapped[datetime] = mapped_column(default=utcnow)


class AlertSubscription(Base):
    """People who follow an indicator, with an optional mute. Owners follow their own indicators."""

    __tablename__ = "alert_subscription"
    user_id: Mapped[str] = mapped_column(
        Uuid(as_uuid=False), ForeignKey("user_account.id", ondelete="CASCADE"), primary_key=True
    )
    indicator_key: Mapped[str] = mapped_column(String(36), primary_key=True)
    muted_until: Mapped[datetime | None]


# --- Platform ---------------------------------------------------------------


class Setting(TrackedMixin, Base):
    __tablename__ = "setting"
    name: Mapped[str] = mapped_column(String(100), unique=True)
    value: Mapped[dict]  # {"v": actual value}


class Job(IdMixin, Base):
    __tablename__ = "job"
    kind: Mapped[str] = mapped_column(String(30), index=True)
    payload: Mapped[dict] = mapped_column(default=dict)
    status: Mapped[str] = mapped_column(String(15), default="queued", index=True)
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    run_after: Mapped[datetime] = mapped_column(default=utcnow)
    created_at: Mapped[datetime] = mapped_column(default=utcnow)
    started_at: Mapped[datetime | None]
    finished_at: Mapped[datetime | None]
    error: Mapped[str] = mapped_column(Text, default="")
    correlation_id: Mapped[str] = mapped_column(String(36), default="")


class IdempotencyKey(Base):
    __tablename__ = "idempotency_key"
    user_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    key: Mapped[str] = mapped_column(String(100), primary_key=True)
    path: Mapped[str] = mapped_column(String(200), primary_key=True)
    response: Mapped[dict]
    status_code: Mapped[int] = mapped_column(Integer)
    created_at: Mapped[datetime] = mapped_column(default=utcnow)


# --- Evidence (append-only, enforced by database triggers) -------------------


class AuditEvent(IdMixin, Base):
    __tablename__ = "audit_event"
    __table_args__ = (Index("ix_audit_at", "at"), Index("ix_audit_action_at", "action", "at"))
    at: Mapped[datetime] = mapped_column(default=utcnow)
    user_id: Mapped[str | None] = mapped_column(String(36), index=True)
    user_name: Mapped[str] = mapped_column(String(320), default="")
    action: Mapped[str] = mapped_column(String(60))
    object_type: Mapped[str] = mapped_column(String(40), default="")
    object_id: Mapped[str] = mapped_column(String(64), default="")
    object_name: Mapped[str] = mapped_column(String(300), default="")
    result: Mapped[str] = mapped_column(String(15), default="success")
    detail: Mapped[dict] = mapped_column(default=dict)
    ip: Mapped[str] = mapped_column(String(64), default="")
    correlation_id: Mapped[str] = mapped_column(String(36), default="")


class QueryLog(IdMixin, Base):
    __tablename__ = "query_log"
    __table_args__ = (Index("ix_query_at", "at"),)
    at: Mapped[datetime] = mapped_column(default=utcnow)
    user_id: Mapped[str | None] = mapped_column(String(36))
    user_name: Mapped[str] = mapped_column(String(320), default="")
    purpose: Mapped[str] = mapped_column(String(40), default="")
    connection_name: Mapped[str] = mapped_column(String(200), default="")
    dataset_path: Mapped[str] = mapped_column(String(500), default="")
    statement: Mapped[str] = mapped_column(Text, default="")
    duration_ms: Mapped[int] = mapped_column(Integer, default=0)
    rows: Mapped[int] = mapped_column(Integer, default=0)
    cached: Mapped[bool] = mapped_column(Boolean, default=False)
    outcome: Mapped[str] = mapped_column(String(30), default="success")
    correlation_id: Mapped[str] = mapped_column(String(36), default="")


class AiCall(IdMixin, Base):
    __tablename__ = "ai_call"
    __table_args__ = (Index("ix_ai_at", "at"),)
    at: Mapped[datetime] = mapped_column(default=utcnow)
    user_id: Mapped[str | None] = mapped_column(String(36), index=True)
    user_name: Mapped[str] = mapped_column(String(320), default="")
    feature: Mapped[str] = mapped_column(String(40))
    model: Mapped[str] = mapped_column(String(100))
    prompt_version: Mapped[str] = mapped_column(String(20), default="")
    tokens_in: Mapped[int] = mapped_column(Integer, default=0)
    tokens_out: Mapped[int] = mapped_column(Integer, default=0)
    cost_usd: Mapped[float] = mapped_column(Float, default=0)
    duration_ms: Mapped[int] = mapped_column(Integer, default=0)
    outcome: Mapped[str] = mapped_column(String(40), default="success")
    correlation_id: Mapped[str] = mapped_column(String(36), default="")


class SystemEvent(IdMixin, Base):
    __tablename__ = "system_event"
    __table_args__ = (Index("ix_system_at", "at"),)
    at: Mapped[datetime] = mapped_column(default=utcnow)
    severity: Mapped[str] = mapped_column(String(10))  # info, warning, error
    area: Mapped[str] = mapped_column(String(30))
    message: Mapped[str] = mapped_column(Text)
    link: Mapped[str] = mapped_column(String(500), default="")
    detail: Mapped[str] = mapped_column(Text, default="")
    correlation_id: Mapped[str] = mapped_column(String(36), default="")
