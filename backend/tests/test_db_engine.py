from __future__ import annotations

from typing import Any

from sqlalchemy.ext.asyncio import create_async_engine

from app import db as db_module
from app.db import build_engine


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
