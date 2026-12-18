from collections.abc import AsyncIterator
from typing import Any

from fastapi import Request
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.orm import DeclarativeBase


class Base(DeclarativeBase):
    pass


SessionFactory = async_sessionmaker[AsyncSession]


def build_engine(database_url: str) -> tuple[AsyncEngine, SessionFactory]:
    # asyncpg only accepts libpq options such as sslmode inside its DSN, and it
    # rejects channel_binding entirely. Neon's pooled endpoint is PgBouncer, so
    # both prepared-statement caches have to stay off.
    url = make_url(database_url)
    sslmode = url.query.get("sslmode")
    query = {
        key: value
        for key, value in url.query.items()
        if key not in {"sslmode", "channel_binding"}
    }
    connect_args: dict[str, Any] = {}
    if sslmode:
        dsn = url.set(drivername="postgresql", query={"sslmode": sslmode})
        connect_args = {
            "dsn": dsn.render_as_string(hide_password=False),
            "statement_cache_size": 0,
            "prepared_statement_cache_size": 0,
        }
    engine = create_async_engine(
        url.set(query=query),
        pool_pre_ping=True,
        connect_args=connect_args,
    )
    factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    return engine, factory


async def get_db_session(request: Request) -> AsyncIterator[AsyncSession]:
    factory: SessionFactory = request.app.state.session_factory
    async with factory() as session:
        yield session


async def get_redis(request: Request) -> Any:
    return request.app.state.redis
