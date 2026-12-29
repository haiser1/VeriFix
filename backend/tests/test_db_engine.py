from __future__ import annotations

from typing import Any

import pytest
from sqlalchemy.exc import DBAPIError, ProgrammingError
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from app import db as db_module
from app.db import ResilientSession, build_engine


def test_build_engine_translates_neon_url(monkeypatch: Any) -> None:
    captured: dict[str, Any] = {}
    real_create_async_engine = create_async_engine

    def capture(url: Any, **kwargs: Any) -> Any:
        captured["url"] = url
        captured["kwargs"] = kwargs
        return real_create_async_engine(url, **kwargs)

    monkeypatch.setattr(db_module, "create_async_engine", capture)
    engine, _ = build_engine(
        "postgresql+asyncpg://u:p@ep-x-pooler.aws.neon.tech/db"
        "?sslmode=require&channel_binding=require"
    )

    assert engine.url.query == {}
    connect_args = captured["kwargs"]["connect_args"]
    assert connect_args["dsn"].endswith("/db?sslmode=require")
    assert "channel_binding" not in connect_args["dsn"]
    assert connect_args["statement_cache_size"] == 0
    assert connect_args["prepared_statement_cache_size"] == 0

    local_engine, _ = build_engine("postgresql+asyncpg://u:p@localhost:5432/db")
    assert "connect_args" in captured["kwargs"]
    assert captured["kwargs"]["connect_args"] == {}
    assert local_engine.url.query == {}


def test_build_engine_uses_the_resilient_session() -> None:
    _, factory = build_engine("postgresql+asyncpg://u:p@localhost:5432/db")

    assert factory.class_ is ResilientSession


class _FakeDialect:
    def __init__(self, disconnect: bool) -> None:
        self._disconnect = disconnect

    def is_disconnect(self, exc: Any, connection: Any, cursor: Any) -> bool:
        return self._disconnect


class _FakeBind:
    def __init__(self, disconnect: bool) -> None:
        self.dialect = _FakeDialect(disconnect)


@pytest.mark.asyncio
async def test_resilient_session_close_swallows_a_disconnect(
    monkeypatch: Any,
) -> None:
    """A pooler that dropped the connection must not turn the request into a 500."""
    error = DBAPIError(
        "SELECT 1",
        {},
        Exception(
            "cannot call Transaction.rollback(): the underlying connection is closed"
        ),
    )

    async def failing_close(self: Any) -> None:
        raise error

    monkeypatch.setattr(AsyncSession, "close", failing_close)
    session = ResilientSession()
    monkeypatch.setattr(session, "get_bind", lambda *a, **kw: _FakeBind(True))

    await session.close()


@pytest.mark.asyncio
async def test_resilient_session_close_still_raises_real_errors(
    monkeypatch: Any,
) -> None:
    """Only a dropped connection is swallowed; a real failure still propagates."""
    error = ProgrammingError("SELECT 1", {}, Exception("no such column"))

    async def failing_close(self: Any) -> None:
        raise error

    monkeypatch.setattr(AsyncSession, "close", failing_close)
    session = ResilientSession()
    monkeypatch.setattr(session, "get_bind", lambda *a, **kw: _FakeBind(False))

    with pytest.raises(ProgrammingError):
        await session.close()
