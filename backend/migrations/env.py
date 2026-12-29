"""Alembic environment. The database address comes from BIHIVE_DATABASE_URL."""

from alembic import context
from sqlalchemy import create_engine

from bihive import models  # noqa: F401  (registers the tables)
from bihive.config import get_settings
from bihive.db import Base, Embedding, UtcDateTime


def render_item(kind, item, _):
    if kind == "type" and isinstance(item, UtcDateTime | Embedding):
        return f"{type(item).__name__}()"
    return False


def run() -> None:
    settings = get_settings()
    options = {"target_metadata": Base.metadata, "render_item": render_item, "render_as_batch": settings.is_sqlite, "compare_type": False}
    if context.is_offline_mode():
        context.configure(url=settings.database_url, literal_binds=True, **options)
        with context.begin_transaction():
            context.run_migrations()
        return
    engine = create_engine(settings.database_url)
    with engine.connect() as connection:
        context.configure(connection=connection, **options)
        with context.begin_transaction():
            context.run_migrations()
    engine.dispose()


run()
