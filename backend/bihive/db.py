"""Database engine, sessions and column types shared by SQLite (local) and PostgreSQL."""

import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime

from sqlalchemy import JSON, DateTime, Integer, String, Uuid, create_engine, event, inspect
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column, sessionmaker
from sqlalchemy.types import TypeDecorator, UserDefinedType

from .config import get_settings

EMBEDDING_DIMENSIONS = 256


def utcnow() -> datetime:
    return datetime.now(UTC)


def new_id() -> str:
    return str(uuid.uuid4())


class UtcDateTime(TypeDecorator):
    """Stores UTC and always returns timezone-aware values, also on SQLite."""

    impl = DateTime(timezone=True)
    cache_ok = True

    def process_bind_param(self, value, dialect):
        if value is None:
            return None
        if value.tzinfo is None:
            raise ValueError("Naive datetime passed to a UTC column")
        value = value.astimezone(UTC)
        return value.replace(tzinfo=None) if dialect.name == "sqlite" else value

    def process_result_value(self, value, dialect):
        if value is None:
            return None
        return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


class _PgVector(UserDefinedType):
    cache_ok = True

    def get_col_spec(self, **_):
        return f"vector({EMBEDDING_DIMENSIONS})"


class Embedding(TypeDecorator):
    """pgvector on PostgreSQL, JSON elsewhere."""

    impl = JSON
    cache_ok = True

    def load_dialect_impl(self, dialect):
        return dialect.type_descriptor(_PgVector() if dialect.name == "postgresql" else JSON())

    def process_bind_param(self, value, dialect):
        if value is None or dialect.name != "postgresql":
            return value
        return "[" + ",".join(f"{v:.6f}" for v in value) + "]"

    def process_result_value(self, value, dialect):
        if isinstance(value, str):
            return [float(v) for v in value.strip("[]").split(",")]
        return value


class Base(DeclarativeBase):
    type_annotation_map = {dict: JSON, list: JSON, datetime: UtcDateTime}


@event.listens_for(Base, "init", propagate=True)
def _fill_defaults(item, _, values):
    """Column defaults apply when an object is made, so code can rely on them before it is saved."""
    for attribute in inspect(type(item)).column_attrs:
        default = attribute.columns[0].default
        if default is not None and attribute.key not in values:
            values[attribute.key] = default.arg(None) if default.is_callable else default.arg


class IdMixin:
    id: Mapped[str] = mapped_column(Uuid(as_uuid=False), primary_key=True, default=new_id)


class TrackedMixin(IdMixin):
    """Identity, authorship and the version used for If-Match checks."""

    created_at: Mapped[datetime] = mapped_column(UtcDateTime, default=utcnow)
    created_by: Mapped[str | None] = mapped_column(String(36), default=None)
    updated_at: Mapped[datetime] = mapped_column(UtcDateTime, default=utcnow, onupdate=utcnow)
    updated_by: Mapped[str | None] = mapped_column(String(36), default=None)
    row_version: Mapped[int] = mapped_column(Integer, default=1)


def _make_engine():
    settings = get_settings()
    if settings.is_sqlite:
        engine = create_engine(
            settings.database_url, connect_args={"check_same_thread": False, "timeout": 30}
        )

        @event.listens_for(engine, "connect")
        def _pragmas(connection, _):
            cursor = connection.cursor()
            cursor.execute("PRAGMA journal_mode=WAL")
            cursor.execute("PRAGMA foreign_keys=ON")
            cursor.close()

        return engine
    return create_engine(settings.database_url, pool_size=10, max_overflow=10, pool_pre_ping=True)


engine = _make_engine()
SessionLocal = sessionmaker(engine, expire_on_commit=False)


@event.listens_for(Session, "before_flush")
def _stamp_authorship(session, *_):
    user_id = session.info.get("user_id")
    for item in session.new:
        if isinstance(item, TrackedMixin):
            item.created_by = item.created_by or user_id
            item.updated_by = item.updated_by or user_id
    for item in session.dirty:
        if isinstance(item, TrackedMixin) and session.is_modified(item):
            item.updated_by = user_id
            item.row_version = (item.row_version or 0) + 1


@contextmanager
def session_scope(user_id: str | None = None) -> Iterator[Session]:
    session = SessionLocal()
    session.info["user_id"] = user_id
    try:
        yield session
        session.commit()
    except BaseException:
        session.rollback()
        raise
    finally:
        session.close()
