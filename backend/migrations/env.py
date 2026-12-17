"""Alembic environment for VeriFix.

The database URL comes from ``DATABASE_URL`` (or ``app.config.get_settings``)
so migrations run against the same database as the application. Async drivers
are supported: Alembic runs the migrations through a synchronous connection
when the URL is async-only.

A caller may also pass an open connection through
``config.attributes["connection"]``; it is then reused instead of opening a
new one.
"""

from __future__ import annotations

import asyncio
from logging.config import fileConfig

from alembic import context
from sqlalchemy import pool
from sqlalchemy.engine import Connection
from sqlalchemy.ext.asyncio import async_engine_from_config

from app.config import get_settings
from app.db import Base
from app.models import (  # noqa: F401 - register ORM mappings
    Incident,
    LlmIntegration,
    NotificationIntegration,
    ObservabilityIntegration,
    Project,
    RemediationEvent,
    RemediationRun,
    SandboxProfile,
    User,
    VcsIntegration,
    Workspace,
    WorkspaceMember,
)

config = context.config

if config.config_file_name is not None:
    # ``fileConfig`` with ``disable_existing_loggers`` would silence the
    # application's own loggers, so only the Alembic loggers are configured.
    fileConfig(config.config_file_name, disable_existing_loggers=False)

if not config.get_main_option("sqlalchemy.url", None):
    config.set_main_option("sqlalchemy.url", get_settings().database_url)

target_metadata = Base.metadata

# The legacy flat integration table is retained after the data migration, so
# it is not part of the models and must not be reported as drift.
LEGACY_TABLE = "project_integrations"
SKIPPED_TABLES = frozenset({LEGACY_TABLE})

# LangGraph's PostgreSQL checkpointer creates its own tables when it starts;
# they are not owned by the application models and must not be reported as
# drift either.
LANGGRAPH_TABLES = frozenset(
    {"checkpoints", "checkpoint_blobs", "checkpoint_writes", "checkpoint_migrations"}
)
SKIPPED_TABLES = SKIPPED_TABLES | LANGGRAPH_TABLES


def include_object(
    object_: object, name: str | None, type_: str, reflected: bool, compare_to: object
) -> bool:
    """Skip tables the migrations deliberately leave behind."""
    if type_ == "table":
        return name not in SKIPPED_TABLES
    if type_ == "index":
        table = getattr(object_, "table", None)
        return getattr(table, "name", None) not in LANGGRAPH_TABLES
    return True


def _run_migrations_offline() -> None:
    context.configure(
        url=config.get_main_option("sqlalchemy.url"),
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        compare_type=True,
        include_object=include_object,
    )
    with context.begin_transaction():
        context.run_migrations()


def _do_run_migrations(connection: Connection) -> None:
    context.configure(
        connection=connection,
        target_metadata=target_metadata,
        compare_type=True,
        include_object=include_object,
        render_as_batch=connection.dialect.name == "sqlite",
    )

    with context.begin_transaction():
        context.run_migrations()


async def _run_async_migrations() -> None:
    connectable = async_engine_from_config(
        config.get_section(config.config_ini_section, {}),
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
    )

    async with connectable.connect() as connection:
        await connection.run_sync(_do_run_migrations)

    await connectable.dispose()


def _run_migrations_online() -> None:
    connection = config.attributes.get("connection")
    if connection is not None:
        _do_run_migrations(connection)
        return

    url = config.get_main_option("sqlalchemy.url", "")
    if "+asyncpg" in url or "+aiosqlite" in url:
        asyncio.run(_run_async_migrations())
        return

    from sqlalchemy import engine_from_config

    connectable = engine_from_config(
        config.get_section(config.config_ini_section, {}),
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
    )
    try:
        with connectable.connect() as new_connection:
            _do_run_migrations(new_connection)
    finally:
        connectable.dispose()


if context.is_offline_mode():
    _run_migrations_offline()
else:
    _run_migrations_online()
