from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from redis.asyncio import Redis
from sqlalchemy import text

from app.api import incidents, integrations, webhooks
from app.config import Settings, get_settings
from app.core.security import configure_encryption
from app.db import Base, SessionFactory, build_engine
from app.schemas import HealthResponse

logger = logging.getLogger(__name__)


def create_app(
    settings: Settings | None = None,
    session_factory: SessionFactory | None = None,
    redis_client: Any | None = None,
) -> FastAPI:
    app_settings = settings or get_settings()
    owns_factory = session_factory is None
    owns_redis = redis_client is None

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        if owns_factory:
            engine, factory = build_engine(app_settings.database_url)
            if app_settings.create_tables_on_startup:
                from app import models  # noqa: F401 - register ORM mappings

                async with engine.begin() as connection:
                    await connection.run_sync(Base.metadata.create_all)
            app.state.db_engine = engine
            app.state.session_factory = factory
        if owns_redis:
            app.state.redis = Redis.from_url(
                app_settings.redis_url, decode_responses=True
            )
        try:
            yield
        finally:
            if owns_redis:
                await app.state.redis.aclose()
            if owns_factory:
                await app.state.db_engine.dispose()

    app = FastAPI(
        title=app_settings.app_name,
        version="0.1.0",
        lifespan=lifespan,
    )
    app.state.settings = app_settings
    if session_factory is not None:
        app.state.session_factory = session_factory
    if redis_client is not None:
        app.state.redis = redis_client

    logging.basicConfig(level=app_settings.log_level.upper())
    configure_encryption(app_settings)

    app.add_middleware(
        CORSMiddleware,
        allow_origins=app_settings.cors_origin_list,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    app.include_router(webhooks.router, prefix="/api/v1")
    app.include_router(incidents.router, prefix="/api/v1")
    app.include_router(integrations.router, prefix="/api/v1")

    @app.get("/healthz", response_model=HealthResponse)
    async def healthz(request: Request) -> JSONResponse:
        database_status = "up"
        redis_status = "up"

        try:
            factory: SessionFactory = request.app.state.session_factory
            async with factory() as session:
                await session.execute(text("SELECT 1"))
        except Exception as exc:  # noqa: BLE001 - health endpoint reports degradation
            logger.warning("Database health check failed: %s", exc)
            database_status = "down"

        try:
            await request.app.state.redis.ping()
        except Exception as exc:  # noqa: BLE001
            logger.warning("Redis health check failed: %s", exc)
            redis_status = "down"

        healthy = database_status == "up" and redis_status == "up"
        body = HealthResponse(
            status="ok" if healthy else "degraded",
            database=database_status,
            redis=redis_status,
        )
        return JSONResponse(
            status_code=200 if healthy else 503,
            content=body.model_dump(),
        )

    return app


app = create_app()
