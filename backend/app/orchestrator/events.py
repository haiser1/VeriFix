"""Trace-event publication to Redis pub/sub for the Phase 4 SSE stream."""

from __future__ import annotations

import logging
from typing import Any, Protocol

from sqlalchemy import update

from app.core.logging_config import bind_log_context, safe_error
from app.db import SessionFactory
from app.models import RemediationEvent, RemediationRun
from app.orchestrator.state import TraceEvent

logger = logging.getLogger(__name__)

_CHANNEL_PREFIX = "verifix:incident:"


def incident_channel(incident_id: str) -> str:
    return f"{_CHANNEL_PREFIX}{incident_id}:events"


class EventPublisher(Protocol):
    async def emit(self, event: TraceEvent) -> None: ...


class RedisEventPublisher:
    """Best-effort publisher. Redis outages must never halt remediation."""

    def __init__(self, redis: Any | None) -> None:
        self._redis = redis

    async def emit(self, event: TraceEvent) -> None:
        if self._redis is None:
            return
        try:
            await self._redis.publish(
                incident_channel(event.incident_id),
                event.model_dump_json(),
            )
        except Exception as exc:  # noqa: BLE001 - observability is best-effort
            logger.warning(
                "trace.redis_publish_failed",
                extra={
                    "event": "trace.redis_publish_failed",
                    "incident_id": event.incident_id,
                    "run_id": event.run_id,
                    "error": safe_error(exc),
                },
            )


class DurableEventPublisher:
    """Persist every trace event before best-effort Redis fan-out."""

    def __init__(self, redis: Any | None, session_factory: SessionFactory) -> None:
        self._redis = RedisEventPublisher(redis)
        self._session_factory = session_factory

    async def emit(self, event: TraceEvent) -> None:
        if event.run_id:
            try:
                with bind_log_context(
                    incident_id=event.incident_id,
                    run_id=event.run_id,
                    component="events",
                ):
                    async with self._session_factory() as session:
                        run = await session.get(RemediationRun, event.run_id)
                        session.add(
                            RemediationEvent(
                                event_id=event.event_id,
                                run_id=event.run_id,
                                incident_id=event.incident_id,
                                workspace_id=run.workspace_id if run is not None else None,
                                node=event.node,
                                event_type=event.event_type,
                                message=event.message,
                                attempt=event.attempt,
                                duration_ms=event.duration_ms,
                                data=event.data,
                                timestamp=event.timestamp,
                            )
                        )
                        await session.execute(
                            update(RemediationRun)
                            .where(RemediationRun.run_id == event.run_id)
                            .values(event_count=RemediationRun.event_count + 1)
                        )
                        await session.commit()
            except Exception as exc:  # noqa: BLE001 - Redis remains best-effort
                logger.warning(
                    "trace.persistence_failed",
                    extra={
                        "event": "trace.persistence_failed",
                        "incident_id": event.incident_id,
                        "run_id": event.run_id,
                        "node": event.node,
                        "event_type": event.event_type,
                        "error": safe_error(exc),
                    },
                )
        await self._redis.emit(event)


class NullEventPublisher:
    async def emit(self, event: TraceEvent) -> None:
        return None
