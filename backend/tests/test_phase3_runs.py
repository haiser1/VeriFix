from __future__ import annotations

from typing import Any, cast

import httpx
import pytest
from fakeredis.aioredis import FakeRedis
from fastapi import FastAPI
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.config import Settings
from app.models import Incident, RemediationEvent, RemediationRun
from app.orchestrator.events import DurableEventPublisher
from app.orchestrator.service import (
    RemediationService,
    reconcile_interrupted_runs,
)
from app.orchestrator.state import make_event


class _NoopSandbox:
    def close(self) -> None:
        return None


async def _add_incident(
    session_factory: async_sessionmaker[AsyncSession],
    incident_id: str,
    *,
    status: str = "escalated",
) -> None:
    async with session_factory() as session:
        session.add(
            Incident(
                incident_id=incident_id,
                fingerprint=f"fingerprint-{incident_id}",
                source="sentry",
                exception_type="TypeError",
                error_summary="NoneType",
                scrubbed_payload={},
                status=status,
            )
        )
        await session.commit()


def _run(incident_id: str, run_id: str, *, status: str = "running") -> RemediationRun:
    return RemediationRun(
        run_id=run_id,
        incident_id=incident_id,
        thread_id=f"thread-{run_id}",
        status=status,
    )


@pytest.mark.asyncio
async def test_durable_publisher_persists_event_and_increments_count(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    await _add_incident(session_factory, "incident-events")
    async with session_factory() as session:
        session.add(_run("incident-events", "run-events"))
        await session.commit()

    redis = FakeRedis(decode_responses=True)
    try:
        publisher = DurableEventPublisher(redis, session_factory)
        event = make_event(
            incident_id="incident-events",
            run_id="run-events",
            node="verifier",
            event_type="status",
            message="verification passed",
            attempt=2,
        )
        await publisher.emit(event)
    finally:
        await redis.aclose()

    async with session_factory() as session:
        stored = await session.get(RemediationEvent, event.event_id)
        run = await session.get(RemediationRun, "run-events")
    assert stored is not None
    assert stored.message == "verification passed"
    assert stored.attempt == 2
    assert run is not None
    assert run.event_count == 1


@pytest.mark.asyncio
async def test_reconcile_marks_active_runs_interrupted(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    await _add_incident(session_factory, "incident-restart", status="patching")
    async with session_factory() as session:
        session.add(_run("incident-restart", "run-restart", status="patching"))
        await session.commit()

    count = await reconcile_interrupted_runs(session_factory)

    async with session_factory() as session:
        run = await session.get(RemediationRun, "run-restart")
        incident = await session.get(Incident, "incident-restart")
    assert count == 1
    assert run is not None
    assert run.status == "interrupted"
    assert run.finished_at is not None
    assert incident is not None
    assert incident.status == "escalated"
    assert "restarted" in incident.failure_reason


@pytest.mark.asyncio
async def test_enqueue_reuses_active_run_and_creates_new_terminal_run(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    await _add_incident(session_factory, "incident-enqueue")
    async with session_factory() as session:
        session.add(_run("incident-enqueue", "run-active", status="running"))
        await session.commit()

    settings = Settings(
        database_url="sqlite+aiosqlite://",
        redis_url="redis://fake:6379/0",
    )
    service = RemediationService(
        settings=settings,
        session_factory=session_factory,
        redis=None,
        sandbox_runner=cast(Any, _NoopSandbox()),
    )
    try:
        assert await service.enqueue("incident-enqueue") == "run-active"

        async with session_factory() as session:
            run = await session.get(RemediationRun, "run-active")
            assert run is not None
            run.status = "escalated"
            await session.commit()

        new_run_id = await service.enqueue("incident-enqueue")
        assert new_run_id is not None
        assert new_run_id != "run-active"
        assert await service.enqueue("missing") is None
    finally:
        service.close()

    async with session_factory() as session:
        runs = (
            (
                await session.execute(
                    select(RemediationRun).where(RemediationRun.incident_id == "incident-enqueue")
                )
            )
            .scalars()
            .all()
        )
        incident = await session.get(Incident, "incident-enqueue")
    assert len(runs) == 2
    assert incident is not None
    assert incident.last_run_id == new_run_id


@pytest.mark.asyncio
async def test_run_and_trace_endpoints_expose_durable_history(
    client: httpx.AsyncClient,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    await _add_incident(session_factory, "incident-history")
    async with session_factory() as session:
        session.add(_run("incident-history", "run-history", status="escalated"))
        session.add(
            RemediationEvent(
                event_id="event-history",
                run_id="run-history",
                incident_id="incident-history",
                node="patcher",
                event_type="error",
                message="patch failed",
                attempt=1,
            )
        )
        await session.commit()

    runs_response = await client.get("/api/v1/incidents/incident-history/runs")
    trace_response = await client.get("/api/v1/incidents/incident-history/trace")

    assert runs_response.status_code == 200
    assert runs_response.json()["total"] == 1
    assert runs_response.json()["items"][0]["run_id"] == "run-history"
    assert trace_response.status_code == 200
    assert trace_response.json()["run_id"] == "run-history"
    assert trace_response.json()["events"][0]["message"] == "patch failed"


@pytest.mark.asyncio
async def test_retry_endpoint_queues_new_run(
    client: httpx.AsyncClient,
    test_app: FastAPI,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    await _add_incident(session_factory, "incident-retry")

    class _FakeService:
        def __init__(self) -> None:
            self.runs: list[tuple[str, str]] = []

        async def enqueue(self, incident_id: str) -> str:
            return f"run-{incident_id}"

        async def run(self, incident_id: str, run_id: str | None = None) -> None:
            self.runs.append((incident_id, run_id or ""))

    service = _FakeService()
    test_app.state.remediation_service = service

    response = await client.post("/api/v1/incidents/incident-retry/retry")

    assert response.status_code == 202
    assert response.json()["run_id"] == "run-incident-retry"
    assert service.runs == [("incident-retry", "run-incident-retry")]


@pytest.mark.asyncio
async def test_trace_without_runs_returns_empty_history(
    client: httpx.AsyncClient,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    await _add_incident(session_factory, "incident-empty")

    response = await client.get("/api/v1/incidents/incident-empty/trace")

    assert response.status_code == 200
    assert response.json()["run_id"] is None
    assert response.json()["events"] == []
