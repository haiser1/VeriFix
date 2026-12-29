"""Liveness/readiness endpoint for the backend."""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable

from fastapi import APIRouter, Request, Response
from sqlalchemy import text

from app.db import SessionFactory
from app.schemas import HealthResponse

logger = logging.getLogger(__name__)

router = APIRouter(tags=["health"])


async def _probe(name: str, check: Callable[[], Awaitable[object]]) -> str:
    try:
        await check()
    except Exception as exc:  # noqa: BLE001 - health endpoint reports degradation
        logger.warning("%s health check failed: %s", name, exc)
        return "down"
    return "up"


@router.get("/healthz", response_model=HealthResponse)
async def healthz(request: Request, response: Response) -> HealthResponse:
    async def check_database() -> None:
        factory: SessionFactory = request.app.state.session_factory
        async with factory() as session:
            await session.execute(text("SELECT 1"))

    database_status = await _probe("Database", check_database)
    redis_status = await _probe("Redis", request.app.state.redis.ping)

    healthy = database_status == "up" and redis_status == "up"
    if not healthy:
        response.status_code = 503
    return HealthResponse(
        status="ok" if healthy else "degraded",
        database=database_status,
        redis=redis_status,
    )
