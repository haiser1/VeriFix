from collections.abc import AsyncIterator
from typing import Any, cast

from fastapi import Request
from sqlalchemy.engine import make_url
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.orm import DeclarativeBase


class Base(DeclarativeBase):
    pass


class ResilientSession(AsyncSession):
    """A session whose close tolerates a connection the pooler already dropped.

    Pooled endpoints such as Neon close idle server-side connections, so a
    session that is torn down after a long request can find its connection gone.
    Rolling back then raises ``InterfaceError`` inside the dependency teardown,
    outside the route's own error handling, which turns a working request into a
    500. A dropped connection is not an application error, so it is swallowed
    here; every other database error still propagates.
    """

    async def close(self) -> None:
        try:
            await super().close()
        except DBAPIError as exc:
            if not self._is_disconnect(exc):
                raise

    def _is_disconnect(self, exc: DBAPIError) -> bool:
        original = getattr(exc, "orig", None)
        if original is None:
            return False
        try:
            dialect = self.get_bind().dialect
            return bool(dialect.is_disconnect(original, None, None))
        except Exception:  # noqa: BLE001 - detection must never mask the error
            return False


SessionFactory = async_sessionmaker[AsyncSession]


def build_engine(
    database_url: str,
    *,
    pool_recycle: int = 300,
    pool_size: int = 5,
    max_overflow: int = 10,
) -> tuple[AsyncEngine, SessionFactory]:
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
        # Recycle before the provider's idle timeout drops the connection.
        pool_recycle=pool_recycle,
        pool_size=pool_size,
        max_overflow=max_overflow,
        connect_args=connect_args,
    )
    factory = async_sessionmaker(
        engine, class_=ResilientSession, expire_on_commit=False
    )
    # ResilientSession is an AsyncSession, but async_sessionmaker is invariant.
    return engine, cast(SessionFactory, factory)


async def get_db_session(request: Request) -> AsyncIterator[AsyncSession]:
    factory: SessionFactory = request.app.state.session_factory
    async with factory() as session:
        yield session


async def get_redis(request: Request) -> Any:
    return request.app.state.redis
