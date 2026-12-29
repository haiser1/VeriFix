"""Application startup and shutdown: database, Redis, checkpointer, queue worker."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import socket
from collections.abc import AsyncIterator, Callable
from contextlib import AbstractAsyncContextManager, AsyncExitStack, asynccontextmanager
from typing import Any

from fastapi import FastAPI
from redis.asyncio import Redis

from app.api import sandboxes
from app.config import Settings
from app.core.logging_config import safe_error
from app.db import build_engine
from app.db_migrations import upgrade_to_head
from app.orchestrator.checkpointer import open_checkpointer
from app.orchestrator.queue import RemediationQueue, run_queue_worker
from app.orchestrator.service import (
    RemediationService,
    reconcile_interrupted_runs,
    run_remediation,
)

logger = logging.getLogger(__name__)

_REDIS_SOCKET_TIMEOUT_SECONDS = 30
_REDIS_CONNECT_TIMEOUT_SECONDS = 10


def build_queue(
    app: FastAPI, settings: Settings, *, redis: Any | None = None
) -> RemediationQueue | None:
    """Create the queue from the app's Redis client, if there is one."""
    if redis is None:
        redis = getattr(app.state, "redis", None)
    if redis is None:
        return None
    # A blocking read must finish before the client socket times out.
    block_ms = max(
        1,
        min(settings.queue_block_ms, _REDIS_SOCKET_TIMEOUT_SECONDS * 1000 - 1_000),
    )
    queue = RemediationQueue(
        redis,
        group=settings.queue_consumer_group,
        consumer=settings.queue_consumer_name or f"worker-{socket.gethostname()}",
        max_len=settings.queue_max_len,
        block_ms=block_ms,
        claim_interval_seconds=settings.queue_claim_interval_seconds,
        claim_min_idle_ms=settings.queue_claim_min_idle_ms,
    )
    app.state.remediation_queue = queue
    return queue


async def _start_queue_worker(
    app: FastAPI,
    settings: Settings,
    service: RemediationService,
    resources: AsyncExitStack,
) -> None:
    """Start the worker that runs queued remediations off the request path."""
    queue = build_queue(app, settings, redis=getattr(app.state, "queue_redis", None))
    if queue is None:
        return
    try:
        await queue.ensure_group()
    except Exception as exc:  # noqa: BLE001 - Redis may be down at startup
        logger.warning(
            "queue.group_create_failed",
            extra={"event": "queue.group_create_failed", "error": safe_error(exc)},
        )
    stop = asyncio.Event()
    app.state.queue_stop = stop
    runner = _queue_runner(service)
    task = asyncio.create_task(
        run_queue_worker(
            queue,
            runner,
            stop=stop,
            max_concurrent=settings.queue_max_concurrent,
        ),
        name="verifix-remediation-worker",
    )
    app.state.queue_task = task

    async def _shutdown() -> None:
        stop.set()
        task.cancel()
        with contextlib.suppress(BaseException):
            await task

    app.state.queue_shutdown = _shutdown
    resources.push_async_callback(_shutdown)
    logger.info(
        "queue.worker_started",
        extra={"event": "queue.worker_started", "consumer": queue.consumer},
    )


def _queue_runner(service: RemediationService) -> Any:
    """Adapt the remediation service to the worker's runner signature."""

    async def _run(
        incident_id: str,
        run_id: str,
        *,
        resume: bool = False,
        restart: bool = False,
    ) -> Any:
        # A queued entry can outlive its run: startup reconciliation marks a
        # crashed run interrupted while the entry is still pending. Skip those
        # rather than re-running a run that was already given up on.
        if not await service.is_run_queued(run_id):
            logger.info(
                "queue.run_skipped",
                extra={
                    "event": "queue.run_skipped",
                    "incident_id": incident_id,
                    "run_id": run_id,
                    "reason": "run_not_queued",
                },
            )
            return
        result = await run_remediation(
            service, incident_id, run_id, resume=resume, restart=restart
        )
        if getattr(result, "status", None) == "busy":
            logger.info(
                "queue.run_busy",
                extra={
                    "event": "queue.run_busy",
                    "incident_id": incident_id,
                    "run_id": run_id,
                    "reason": "distributed_lock_held",
                },
            )
            return False
        return result

    return _run


async def _reconcile_interrupted(app: FastAPI) -> None:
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


def build_lifespan(
    settings: Settings,
    *,
    owns_factory: bool,
    owns_redis: bool,
) -> Callable[[FastAPI], AbstractAsyncContextManager[None]]:
    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        async with AsyncExitStack() as resources:
            if owns_factory:
                engine, factory = build_engine(
                    settings.database_url,
                    pool_recycle=settings.db_pool_recycle_seconds,
                    pool_size=settings.db_pool_size,
                    max_overflow=settings.db_max_overflow,
                )
                if settings.run_migrations_on_startup:
                    from app import models  # noqa: F401 - register ORM mappings

                    async with engine.begin() as connection:
                        await connection.run_sync(
                            lambda sync: upgrade_to_head(sync, settings.database_url)
                        )
                app.state.db_engine = engine
                app.state.session_factory = factory
                resources.push_async_callback(engine.dispose)
            if owns_redis:
                app.state.redis = Redis.from_url(
                    settings.redis_url,
                    decode_responses=True,
                    # Managed Redis (Upstash, Layerbase) drops idle connections
                    # without a FIN, so a dead pooled socket must fail fast and
                    # be replaced instead of hanging a request.
                    socket_timeout=_REDIS_SOCKET_TIMEOUT_SECONDS,
                    socket_connect_timeout=_REDIS_CONNECT_TIMEOUT_SECONDS,
                    health_check_interval=30,
                )
                resources.push_async_callback(app.state.redis.aclose)
                # The worker's blocking XREADGROUP gets its own connection pool
                # so it cannot starve request-path Redis commands.
                app.state.queue_redis = Redis.from_url(
                    settings.redis_url,
                    decode_responses=True,
                    socket_timeout=_REDIS_SOCKET_TIMEOUT_SECONDS,
                    socket_connect_timeout=_REDIS_CONNECT_TIMEOUT_SECONDS,
                    health_check_interval=30,
                )
                resources.push_async_callback(app.state.queue_redis.aclose)

            await _reconcile_interrupted(app)

            checkpointer = await resources.enter_async_context(open_checkpointer(settings))
            app.state.checkpointer = checkpointer
            remediation_service = RemediationService(
                settings=settings,
                session_factory=app.state.session_factory,
                redis=app.state.redis,
                checkpointer=checkpointer,
            )
            app.state.remediation_service = remediation_service
            resources.callback(remediation_service.close)
            await _start_queue_worker(app, settings, remediation_service, resources)
            yield

    return lifespan
