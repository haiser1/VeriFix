"""Server-Sent Events stream for live remediation traces.

The stream replays durable ``RemediationEvent`` rows first, then follows the
existing Redis incident channel. It also emits ``status`` frames whenever the
run status changes, and ``done`` once the run reaches a terminal state.
PostgreSQL remains the source of truth: if Redis pub/sub is unavailable, the
stream falls back to bounded database polling so the dashboard still receives
every event and status change.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import time
from collections.abc import AsyncGenerator
from datetime import datetime
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request, status
from fastapi.responses import StreamingResponse
from pydantic import ValidationError
from sqlalchemy import select

from app.core.auth import get_current_tenant
from app.core.tenancy import TenantContext, scope_to_workspace
from app.db import SessionFactory
from app.models import Incident, RemediationEvent, RemediationRun
from app.orchestrator.events import incident_channel
from app.orchestrator.state import TraceEvent
from app.schemas import RemediationEventRead, RemediationRunRead, remediation_run_read

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/incidents", tags=["stream"])

TenantDep = Annotated[TenantContext, Depends(get_current_tenant)]

_POLL_SECONDS = 0.75
_HEARTBEAT_SECONDS = 15.0
_REPLAY_LIMIT = 2_000
_TERMINAL_STATUSES = frozenset(
    {"awaiting_approval", "resolved", "escalated", "failed", "interrupted"}
)


@router.get("/{incident_id}/stream")
async def stream_incident_trace(
    incident_id: str,
    request: Request,
    run_id: str | None = Query(default=None, max_length=32),
    last_event_id: str | None = Query(default=None, max_length=64),
    last_event_id_header: str | None = Header(default=None, alias="Last-Event-ID"),
    *,
    tenant: TenantDep,
) -> StreamingResponse:
    """Stream persisted then live trace events as SSE.

    ``Last-Event-ID`` is honoured for browser reconnects; the query parameter
    is useful for server-side clients and tests.
    """
    factory: SessionFactory | None = getattr(request.app.state, "session_factory", None)
    if factory is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Incident storage is not initialized",
        )

    selected_run = await _resolve_run(factory, incident_id, run_id, tenant)
    cursor = last_event_id_header or last_event_id
    redis = getattr(request.app.state, "redis", None)
    showcase = request.app.state.settings.validated_demo_showcase_pr_url
    queue_limit = request.app.state.settings.queue_max_concurrent
    return StreamingResponse(
        _trace_stream(
            factory=factory,
            redis=redis,
            incident_id=incident_id,
            run_id=selected_run.run_id,
            cursor=cursor,
            showcase_pr_url=showcase,
            queue_max_concurrent=queue_limit,
        ),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache, no-transform",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


async def _resolve_run(
    factory: SessionFactory,
    incident_id: str,
    run_id: str | None,
    tenant: TenantContext,
) -> RemediationRun:
    async with factory() as session:
        incident = await session.scalar(
            select(Incident).where(
                Incident.incident_id == incident_id,
                scope_to_workspace(Incident.workspace_id, tenant),
            )
        )
        if incident is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Incident not found",
            )
        if run_id is not None:
            run = await session.scalar(
                select(RemediationRun).where(
                    RemediationRun.run_id == run_id,
                    RemediationRun.incident_id == incident_id,
                )
            )
            if run is None:
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail="Remediation run not found",
                )
            return run
        run = await session.scalar(
            select(RemediationRun)
            .where(RemediationRun.incident_id == incident_id)
            .order_by(RemediationRun.created_at.desc())
            .limit(1)
        )
        if run is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Remediation run not found",
            )
        return run


async def _trace_stream(
    *,
    factory: SessionFactory,
    redis: Any | None,
    incident_id: str,
    run_id: str,
    cursor: str | None,
    showcase_pr_url: str | None = None,
    queue_max_concurrent: int | None = None,
) -> AsyncGenerator[str, None]:
    seen: set[str] = set()
    last_timestamp: datetime | None = None
    pubsub: Any | None = None
    channel = incident_channel(incident_id)

    try:
        replay = await _load_events(factory, incident_id, run_id, after_event_id=cursor)
        for event in replay:
            seen.add(event.event_id)
            last_timestamp = event.timestamp
            yield _format_event(event)

        run = await _run_snapshot(factory, run_id, queue_max_concurrent=queue_max_concurrent)
        run_status = str(run.status) if run is not None else "interrupted"
        if run is not None:
            yield _status_event(run, showcase_pr_url)
        last_status = run_status
        if run_status in _TERMINAL_STATUSES:
            yield await _done_event(
                factory, run_id, showcase_pr_url, queue_max_concurrent=queue_max_concurrent
            )
            return

        if redis is not None:
            try:
                pubsub = redis.pubsub()
                await pubsub.subscribe(channel)
            except Exception as exc:  # noqa: BLE001 - polling remains available
                logger.warning("SSE Redis subscription failed: %s", exc)
                pubsub = None

        last_heartbeat = time.monotonic()
        while True:
            emitted = False

            if pubsub is not None:
                message = await _redis_message(pubsub)
                live_event = _event_from_redis(message, incident_id, run_id)
                if live_event is not None and live_event.event_id not in seen:
                    seen.add(live_event.event_id)
                    last_timestamp = live_event.timestamp
                    emitted = True
                    yield _format_event(live_event)
            else:
                await asyncio.sleep(_POLL_SECONDS)

            for event in await _load_events(
                factory,
                incident_id,
                run_id,
                after_timestamp=last_timestamp,
                exclude=seen,
            ):
                seen.add(event.event_id)
                last_timestamp = event.timestamp
                emitted = True
                yield _format_event(event)

            run = await _run_snapshot(factory, run_id, queue_max_concurrent=queue_max_concurrent)
            run_status = str(run.status) if run is not None else "interrupted"
            if run is not None and run_status != last_status:
                last_status = run_status
                yield _status_event(run, showcase_pr_url)
            if run_status in _TERMINAL_STATUSES:
                for event in await _load_events(
                    factory,
                    incident_id,
                    run_id,
                    after_timestamp=last_timestamp,
                    exclude=seen,
                ):
                    seen.add(event.event_id)
                    last_timestamp = event.timestamp
                    emitted = True
                    yield _format_event(event)
                yield await _done_event(
                    factory, run_id, showcase_pr_url, queue_max_concurrent=queue_max_concurrent
                )
                return

            if not emitted and time.monotonic() - last_heartbeat >= _HEARTBEAT_SECONDS:
                last_heartbeat = time.monotonic()
                yield ": heartbeat\n\n"
    finally:
        if pubsub is not None:
            with contextlib.suppress(Exception):
                await pubsub.unsubscribe(channel)
            with contextlib.suppress(Exception):
                await pubsub.aclose()


async def _redis_message(pubsub: Any) -> dict[str, Any] | None:
    try:
        message = await pubsub.get_message(
            ignore_subscribe_messages=True,
            timeout=_POLL_SECONDS,
        )
    except Exception as exc:  # noqa: BLE001 - DB polling remains available
        logger.warning("SSE Redis read failed: %s", exc)
        await asyncio.sleep(_POLL_SECONDS)
        return None
    return message if isinstance(message, dict) else None


def _event_from_redis(
    message: dict[str, Any] | None, incident_id: str, run_id: str
) -> RemediationEventRead | None:
    if message is None or message.get("type") != "message":
        return None
    payload = message.get("data")
    if isinstance(payload, bytes):
        payload = payload.decode("utf-8", errors="replace")
    if not isinstance(payload, str):
        return None
    try:
        event = TraceEvent.model_validate_json(payload)
    except ValidationError:
        return None
    if event.incident_id != incident_id or event.run_id != run_id:
        return None
    return RemediationEventRead.model_validate(event.model_dump(mode="python"))


async def _load_events(
    factory: SessionFactory,
    incident_id: str,
    run_id: str,
    *,
    after_event_id: str | None = None,
    after_timestamp: datetime | None = None,
    exclude: set[str] | None = None,
) -> list[RemediationEventRead]:
    async with factory() as session:
        query = select(RemediationEvent).where(
            RemediationEvent.incident_id == incident_id,
            RemediationEvent.run_id == run_id,
        )
        if after_timestamp is not None:
            query = query.where(RemediationEvent.timestamp >= after_timestamp)
        query = query.order_by(RemediationEvent.timestamp.asc()).limit(_REPLAY_LIMIT)
        rows = list((await session.execute(query)).scalars())
        if after_event_id is not None:
            cursor_index = next(
                (index for index, row in enumerate(rows) if row.event_id == after_event_id),
                None,
            )
            if cursor_index is not None:
                rows = rows[cursor_index + 1 :]
        excluded = exclude or set()
        return [
            RemediationEventRead.model_validate(row) for row in rows if row.event_id not in excluded
        ]


async def _run_snapshot(
    factory: SessionFactory, run_id: str, *, queue_max_concurrent: int | None = None
) -> RemediationRunRead | None:
    async with factory() as session:
        run = await session.get(RemediationRun, run_id)
        if run is None:
            return None
        return remediation_run_read(run, queue_max_concurrent=queue_max_concurrent)


async def _done_event(
    factory: SessionFactory,
    run_id: str,
    showcase_pr_url: str | None = None,
    *,
    queue_max_concurrent: int | None = None,
) -> str:
    async with factory() as session:
        run = await session.get(RemediationRun, run_id)
        if run is None:
            payload = {"run_id": run_id, "status": "interrupted"}
        else:
            payload = remediation_run_read(
                run,
                showcase_pr_url=showcase_pr_url,
                queue_max_concurrent=queue_max_concurrent,
            ).model_dump(mode="json")
    return _format_sse("done", payload)


def _status_event(run: RemediationRunRead, showcase_pr_url: str | None = None) -> str:
    if run.pr_mode == "simulated" and showcase_pr_url:
        run = run.model_copy(update={"showcase_pr_url": showcase_pr_url})
    return _format_sse("status", run.model_dump(mode="json"))


def _format_event(event: RemediationEventRead) -> str:
    return _format_sse(
        "trace",
        event.model_dump(mode="json"),
        event_id=event.event_id,
    )


def _format_sse(event_name: str, data: dict[str, Any], *, event_id: str | None = None) -> str:
    lines: list[str] = []
    if event_id:
        lines.append(f"id: {event_id}")
    lines.append(f"event: {event_name}")
    lines.append(f"data: {json.dumps(data, separators=(',', ':'))}")
    return "\n".join(lines) + "\n\n"
