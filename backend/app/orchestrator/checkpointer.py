"""LangGraph checkpointer selection and PostgreSQL setup."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any, cast
from urllib.parse import urlsplit, urlunsplit

from langgraph.checkpoint.memory import InMemorySaver
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from langgraph.checkpoint.serde.jsonplus import JsonPlusSerializer

from app.config import Settings


def psycopg_connection_url(database_url: str) -> str:
    """Convert SQLAlchemy async URLs into a libpq/psycopg connection string."""
    parts = urlsplit(database_url)
    scheme = parts.scheme
    if scheme in {"postgresql+asyncpg", "postgresql+psycopg"}:
        scheme = "postgresql"
    if scheme not in {"postgresql", "postgres"}:
        raise ValueError("LangGraph PostgreSQL checkpointer requires PostgreSQL")
    if not parts.hostname:
        raise ValueError("PostgreSQL URL is missing a host")
    netloc = parts.hostname
    if parts.port:
        netloc = f"{netloc}:{parts.port}"
    if parts.username:
        credentials = parts.username
        if parts.password:
            credentials = f"{credentials}:{parts.password}"
        netloc = f"{credentials}@{netloc}"
    return urlunsplit((scheme, netloc, parts.path, parts.query, parts.fragment))


def incident_state_serde() -> JsonPlusSerializer:
    return JsonPlusSerializer(allowed_msgpack_modules=[("app.orchestrator.state", "TraceEvent")])


def _is_postgres(database_url: str) -> bool:
    return database_url.startswith(("postgresql://", "postgresql+", "postgres://"))


@asynccontextmanager
async def open_checkpointer(settings: Settings) -> AsyncIterator[Any]:
    """Open a durable PostgreSQL saver, or in-memory for SQLite/test settings."""
    serde = incident_state_serde()
    if not _is_postgres(settings.database_url):
        yield InMemorySaver(serde=serde)
        return

    from psycopg.rows import dict_row
    from psycopg_pool import AsyncConnectionPool

    connection_url = psycopg_connection_url(settings.database_url)
    # A pooled saver hands each checkpoint operation its own connection, so the
    # saver does not hold one connection for the whole process and concurrent
    # runs no longer serialize on a single connection.
    pool = AsyncConnectionPool(
        connection_url,
        min_size=settings.checkpointer_pool_min_size,
        max_size=settings.checkpointer_pool_max_size,
        max_lifetime=settings.checkpointer_pool_max_lifetime_seconds,
        open=False,
        kwargs={"autocommit": True, "prepare_threshold": 0, "row_factory": dict_row},
    )
    await pool.open(wait=True, timeout=30)
    try:
        # The saver accepts a pool but its annotation only covers a single
        # connection, so the pool needs a cast.
        saver = AsyncPostgresSaver(conn=cast(Any, pool), serde=serde)
        await saver.setup()
        yield saver
    finally:
        await pool.close()
