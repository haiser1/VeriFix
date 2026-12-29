"""FastAPI application factory: wiring, middleware, routers, error handlers."""

from __future__ import annotations

import logging
from typing import Any

from fastapi import FastAPI, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from app.api import (
    auth,
    demo,
    health,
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
from app.db import SessionFactory
from app.lifecycle import build_lifespan, build_queue
from app.observability.sentry import capture_exception, configure_sentry

logger = logging.getLogger(__name__)

API_PREFIX = "/api/v1"

ROUTERS = (
    webhooks.router,
    incidents.router,
    hitl.router,
    demo.router,
    stream.router,
    sandboxes.router,
    integrations.router,
    projects.router,
    auth.router,
    workspaces.router,
    integrations_github.router,
    integrations_sentry.router,
)


def _register_exception_handlers(app: FastAPI) -> None:
    @app.exception_handler(RequestValidationError)
    async def validation_exception_handler(
        request: Request, exc: RequestValidationError
    ) -> JSONResponse:
        errors = jsonable_encoder(exc.errors())
        log_validation_failure(request, errors, getattr(exc, "body", None))
        return JSONResponse(status_code=422, content={"detail": errors})

    @app.exception_handler(Exception)
    async def unhandled_exception_handler(request: Request, exc: Exception) -> JSONResponse:
        logger.error(
            "request.unhandled_exception",
            exc_info=exc,
            extra={"event": "http.unhandled_exception", **request_log_fields(request)},
        )
        capture_exception(exc)
        return JSONResponse(status_code=500, content={"detail": "Internal Server Error"})


def create_app(
    settings: Settings | None = None,
    session_factory: SessionFactory | None = None,
    redis_client: Any | None = None,
) -> FastAPI:
    app_settings = settings or get_settings()

    app = FastAPI(
        title=app_settings.app_name,
        version="0.1.0",
        lifespan=build_lifespan(
            app_settings,
            owns_factory=session_factory is None,
            owns_redis=redis_client is None,
        ),
    )
    app.state.settings = app_settings
    if session_factory is not None:
        app.state.session_factory = session_factory
    if redis_client is not None:
        app.state.redis = redis_client
        # Build the queue now so endpoints can enqueue even when the lifespan
        # has not run (tests, and any ASGI host that skips startup).
        build_queue(app, app_settings)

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

    app.include_router(health.router)
    for router in ROUTERS:
        app.include_router(router, prefix=API_PREFIX)

    _register_exception_handlers(app)
    return app


app = create_app()
