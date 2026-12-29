from __future__ import annotations

import asyncio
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
async def test_reconcile_leaves_queued_runs_for_the_queue(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    await _add_incident(session_factory, "incident-queued", status="queued")
    await _add_incident(session_factory, "incident-running", status="running")
    async with session_factory() as session:
        session.add(_run("incident-queued", "run-queued", status="queued"))
        session.add(_run("incident-running", "run-running", status="running"))
        await session.commit()

    count = await reconcile_interrupted_runs(session_factory)

    async with session_factory() as session:
        queued_run = await session.get(RemediationRun, "run-queued")
        queued_incident = await session.get(Incident, "incident-queued")
        running_run = await session.get(RemediationRun, "run-running")
    assert count == 1
    assert queued_run is not None
    assert queued_run.status == "queued"
    assert queued_run.finished_at is None
    assert queued_incident is not None
    assert queued_incident.status == "queued"
    assert running_run is not None
    assert running_run.status == "interrupted"


@pytest.mark.asyncio
async def test_remediate_endpoint_commits_run_before_enqueue(
    client: httpx.AsyncClient,
    test_app: FastAPI,
    session_factory: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await _add_incident(session_factory, "incident-commit")
    service = RemediationService(
        settings=Settings(
            database_url="sqlite+aiosqlite://",
            redis_url="redis://fake:6379/0",
        ),
        session_factory=session_factory,
        redis=None,
        sandbox_runner=cast(Any, _NoopSandbox()),
    )
    test_app.state.remediation_service = service
    observed: list[str | None] = []

    async def _record_enqueue(
        request: Any, incident_id: str, run_id: str, **kwargs: Any
    ) -> str:
        async with session_factory() as check_session:
            run = await check_session.get(RemediationRun, run_id)
        observed.append(run.status if run is not None else None)
        return "1-0"

    monkeypatch.setattr("app.api.incidents.enqueue_run_for_worker", _record_enqueue)
    try:
        response = await client.post("/api/v1/incidents/incident-commit/remediate")
    finally:
        service.close()

    assert response.status_code == 202
    assert observed == ["queued"]


@pytest.mark.asyncio
async def test_queue_runner_returns_false_when_distributed_lock_is_held(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    await _add_incident(session_factory, "incident-lock")
    async with session_factory() as session:
        session.add(_run("incident-lock", "run-lock", status="queued"))
        await session.commit()

    redis = FakeRedis(decode_responses=True)
    await redis.set("verifix:remediation:incident-lock", "another-worker")
    service = RemediationService(
        settings=Settings(
            database_url="sqlite+aiosqlite://",
            redis_url="redis://fake:6379/0",
        ),
        session_factory=session_factory,
        redis=redis,
        sandbox_runner=cast(Any, _NoopSandbox()),
    )
    from app.lifecycle import _queue_runner

    runner = _queue_runner(service)
    try:
        result = await runner("incident-lock", "run-lock")
    finally:
        service.close()
        await redis.aclose()

    assert result is False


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
            run.status = "awaiting_approval"
            await session.commit()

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
async def test_concurrent_enqueue_creates_one_active_run_per_incident(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    await _add_incident(session_factory, "incident-concurrent")
    service = RemediationService(
        settings=Settings(
            database_url="sqlite+aiosqlite://",
            redis_url="redis://fake:6379/0",
        ),
        session_factory=session_factory,
        redis=None,
        sandbox_runner=cast(Any, _NoopSandbox()),
    )
    try:
        outcomes = await asyncio.gather(
            *(service.enqueue_run("incident-concurrent") for _ in range(5))
        )
    finally:
        service.close()

    run_ids = {run_id for run_id, _ in outcomes}
    assert len(run_ids) == 1
    assert sum(1 for _, created in outcomes if created) == 1

    async with session_factory() as session:
        runs = (
            (
                await session.execute(
                    select(RemediationRun).where(
                        RemediationRun.incident_id == "incident-concurrent"
                    )
                )
            )
            .scalars()
            .all()
        )
    assert len(runs) == 1


@pytest.mark.asyncio
async def test_remediation_endpoint_does_not_schedule_duplicate_active_run(
    client: httpx.AsyncClient,
    test_app: FastAPI,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    await _add_incident(session_factory, "incident-active")

    class _ActiveService:
        def __init__(self) -> None:
            self.ran: list[tuple[str, str | None]] = []

        async def enqueue_run(self, incident_id: str) -> tuple[str, bool]:
            return "run-existing", False

        async def run(self, incident_id: str, run_id: str | None = None) -> None:
            self.ran.append((incident_id, run_id))

    service = _ActiveService()
    test_app.state.remediation_service = service

    response = await client.post("/api/v1/incidents/incident-active/remediate")

    assert response.status_code == 202
    assert response.json()["run_id"] == "run-existing"
    assert "already active" in response.json()["message"]
    assert service.ran == []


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
    queued = await test_app.state.remediation_queue.entries()
    assert [(work.incident_id, work.run_id) for work in queued] == [
        ("incident-retry", "run-incident-retry")
    ]
    assert service.runs == []


@pytest.mark.asyncio
async def test_retry_endpoint_requests_resume_and_remediate_does_not(
    client: httpx.AsyncClient,
    test_app: FastAPI,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    await _add_incident(session_factory, "incident-resume")

    class _ResumeService:
        def __init__(self) -> None:
            self.runs: list[tuple[str, str, bool]] = []

        async def enqueue_run(self, incident_id: str) -> tuple[str, bool]:
            return f"run-{incident_id}", True

        async def run(
            self,
            incident_id: str,
            run_id: str | None = None,
            *,
            resume: bool = False,
        ) -> None:
            self.runs.append((incident_id, run_id or "", resume))

    service = _ResumeService()
    test_app.state.remediation_service = service

    retry_response = await client.post("/api/v1/incidents/incident-resume/retry")
    remediate_response = await client.post("/api/v1/incidents/incident-resume/remediate")

    assert retry_response.status_code == 202
    assert remediate_response.status_code == 202
    queued = await test_app.state.remediation_queue.entries()
    assert [(work.incident_id, work.run_id, work.resume) for work in queued] == [
        ("incident-resume", "run-incident-resume", True),
        ("incident-resume", "run-incident-resume", False),
    ]
    assert service.runs == []


@pytest.mark.asyncio
async def test_retry_full_stop_and_resume_endpoints(
    client: httpx.AsyncClient,
    test_app: FastAPI,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    await _add_incident(session_factory, "incident-controls")

    class _ControlService:
        def __init__(self) -> None:
            self.runs: list[tuple[str, str, bool, bool]] = []
            self.stops: list[tuple[str, str | None]] = []
            self.retry_modes: list[str] = []

        async def prepare_retry(
            self, incident_id: str, *, mode: str = "failed"
        ) -> tuple[str, str]:
            self.retry_modes.append(mode)
            return "run-controls", "queued"

        async def prepare_resume(self, incident_id: str) -> tuple[str, str]:
            return "run-controls", "queued"

        async def request_stop(
            self, incident_id: str, run_id: str | None = None
        ) -> tuple[str, str]:
            self.stops.append((incident_id, run_id))
            return "run-controls", "stopping"

        async def run(
            self,
            incident_id: str,
            run_id: str | None = None,
            *,
            resume: bool = False,
            restart: bool = False,
        ) -> None:
            self.runs.append((incident_id, run_id or "", resume, restart))

    service = _ControlService()
    test_app.state.remediation_service = service

    retry_response = await client.post("/api/v1/incidents/incident-controls/retry?mode=full")
    stop_response = await client.post(
        "/api/v1/incidents/incident-controls/stop?run_id=run-controls"
    )
    resume_response = await client.post("/api/v1/incidents/incident-controls/resume")

    assert retry_response.status_code == 202
    assert retry_response.json()["run_id"] == "run-controls"
    assert stop_response.status_code == 202
    assert stop_response.json()["status"] == "pausing"
    assert resume_response.status_code == 202
    assert resume_response.json()["run_id"] == "run-controls"
    queued = await test_app.state.remediation_queue.entries()
    assert [(work.incident_id, work.run_id, work.resume, work.restart) for work in queued] == [
        ("incident-controls", "run-controls", False, False),
        ("incident-controls", "run-controls", True, False),
    ]
    assert service.runs == []
    assert service.retry_modes == ["full"]
    assert service.stops == [("incident-controls", "run-controls")]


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
