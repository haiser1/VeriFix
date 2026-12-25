from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from contextlib import AsyncExitStack, asynccontextmanager
from typing import Any

from fastapi import FastAPI, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from redis.asyncio import Redis
from sqlalchemy import text

from app.api import (
    auth,
    demo,
    hitl,
    incidents,
    integrations,
    integrations_github,
    integrations_sentry,
    projects,
    sandboxes,
    stream,
    webhooks,
    workspaces,
)
from app.config import Settings, get_settings
from app.core.logging_config import (
    RequestContextMiddleware,
    configure_logging,
    log_validation_failure,
    request_log_fields,
)
from app.core.security import configure_encryption
from app.db import SessionFactory, build_engine
from app.db_migrations import upgrade_to_head
from app.observability.sentry import capture_exception, configure_sentry
from app.orchestrator.checkpointer import open_checkpointer
from app.orchestrator.service import RemediationService, reconcile_interrupted_runs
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
        async with AsyncExitStack() as resources:
            if owns_factory:
                engine, factory = build_engine(app_settings.database_url)
                if app_settings.run_migrations_on_startup:
                    from app import models  # noqa: F401 - register ORM mappings

                    async with engine.begin() as connection:
                        await connection.run_sync(
                            lambda sync: upgrade_to_head(sync, app_settings.database_url)
                        )
                app.state.db_engine = engine
                app.state.session_factory = factory
                resources.push_async_callback(engine.dispose)
            if owns_redis:
                app.state.redis = Redis.from_url(
                    app_settings.redis_url,
                    decode_responses=True,
                    # Managed Redis (Upstash, Layerbase) drops idle connections
                    # without a FIN, so a dead pooled socket must fail fast and
                    # be replaced instead of hanging a request.
                    socket_timeout=30,
                    socket_connect_timeout=10,
                    health_check_interval=30,
                )
                resources.push_async_callback(app.state.redis.aclose)

            try:
                interrupted = await reconcile_interrupted_runs(app.state.session_factory)
                if interrupted:
                    logger.warning(
                        "Marked %s interrupted remediation run(s) after startup",
                        interrupted,
                    )
                stuck_builds = await sandboxes.reconcile_interrupted_sandbox_builds(
                    app.state.session_factory
                )
                if stuck_builds:
                    logger.warning(
                        "Marked %s interrupted sandbox build(s) after startup",
                        stuck_builds,
                    )
            except Exception as exc:  # noqa: BLE001 - migrations may not have run yet
                logger.warning("Could not reconcile interrupted work: %s", exc)

            checkpointer = await resources.enter_async_context(open_checkpointer(app_settings))
            app.state.checkpointer = checkpointer
            remediation_service = RemediationService(
                settings=app_settings,
                session_factory=app.state.session_factory,
                redis=app.state.redis,
                checkpointer=checkpointer,
            )
            app.state.remediation_service = remediation_service
            resources.callback(remediation_service.close)
            yield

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

    configure_logging(app_settings)
    configure_sentry(app_settings)
    configure_encryption(app_settings)

    app.add_middleware(
        CORSMiddleware,
        allow_origins=app_settings.cors_origin_list,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
        expose_headers=["X-Request-ID"],
    )
    app.add_middleware(RequestContextMiddleware)

    app.include_router(webhooks.router, prefix="/api/v1")
    app.include_router(incidents.router, prefix="/api/v1")
    app.include_router(hitl.router, prefix="/api/v1")
    app.include_router(demo.router, prefix="/api/v1")
    app.include_router(stream.router, prefix="/api/v1")
    app.include_router(sandboxes.router, prefix="/api/v1")
    app.include_router(integrations.router, prefix="/api/v1")
    app.include_router(projects.router, prefix="/api/v1")
    app.include_router(auth.router, prefix="/api/v1")
    app.include_router(workspaces.router, prefix="/api/v1")
    app.include_router(integrations_github.router, prefix="/api/v1")
    app.include_router(integrations_sentry.router, prefix="/api/v1")

    @app.exception_handler(RequestValidationError)
    async def validation_exception_handler(
        request: Request, exc: RequestValidationError
    ) -> JSONResponse:
        errors = jsonable_encoder(exc.errors())
        log_validation_failure(request, errors, getattr(exc, "body", None))
        return JSONResponse(
            status_code=422,
            content={"detail": errors},
        )

    @app.exception_handler(Exception)
    async def unhandled_exception_handler(request: Request, exc: Exception) -> JSONResponse:
        logger.error(
            "request.unhandled_exception",
            exc_info=exc,
            extra={"event": "http.unhandled_exception", **request_log_fields(request)},
        )
        capture_exception(exc)
        return JSONResponse(
            status_code=500,
            content={"detail": "Internal Server Error"},
        )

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
