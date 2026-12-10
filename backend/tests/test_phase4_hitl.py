from __future__ import annotations

from datetime import UTC, datetime

import httpx
import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.db import SessionFactory
from app.models import Incident, RemediationEvent, RemediationRun


async def _seed(
    factory: async_sessionmaker[AsyncSession],
    *,
    incident_id: str = "incident-hitl",
    run_id: str = "run-hitl",
    run_status: str = "awaiting_approval",
    pr_url: str | None = "https://github.com/example/repo/pull/7",
) -> None:
    async with factory() as session:
        session.add(
            Incident(
                incident_id=incident_id,
                fingerprint=f"fingerprint-{incident_id}",
                source="sentry",
                exception_type="TypeError",
                error_summary="NoneType",
                repo_url="example/repo",
                service_name="orders-api",
                scrubbed_payload={},
                status=run_status,
                last_run_id=run_id,
            )
        )
        session.add(
            RemediationRun(
                run_id=run_id,
                incident_id=incident_id,
                thread_id=run_id,
                status=run_status,
                attempt_count=1,
                confidence_score=0.91,
                pr_url=pr_url,
                branch_name="fix/verifix-demo",
                event_count=3,
                created_at=datetime.now(UTC),
            )
        )
        await session.commit()


@pytest.mark.asyncio
async def test_approve_marks_run_and_incident_resolved(
    client: httpx.AsyncClient,
    session_factory: SessionFactory,
) -> None:
    await _seed(session_factory)

    response = await client.post(
        "/api/v1/incidents/incident-hitl/approve",
        json={"reason": "Reviewed the diff and tests"},
    )

    assert response.status_code == 200
    body = response.json()
    assert body["decision"] == "approved"
    assert body["status"] == "resolved"
    assert body["pr_closed"] is False

    async with session_factory() as session:
        incident = await session.get(Incident, "incident-hitl")
        run = await session.get(RemediationRun, "run-hitl")
        event = await session.scalar(
            select(RemediationEvent).where(
                RemediationEvent.run_id == "run-hitl",
                RemediationEvent.node == "hitl",
            )
        )
    assert incident is not None and incident.status == "resolved"
    assert run is not None and run.status == "resolved"
    assert run.finished_at is not None
    assert run.event_count == 4
    assert event is not None
    assert event.data["decision"] == "approved"
    assert event.data["reason"] == "Reviewed the diff and tests"


@pytest.mark.asyncio
async def test_reject_marks_run_escalated_and_records_reason(
    client: httpx.AsyncClient,
    session_factory: SessionFactory,
) -> None:
    await _seed(session_factory, pr_url=None)

    response = await client.post(
        "/api/v1/incidents/incident-hitl/reject",
        json={"reason": "Patch is too broad"},
    )

    assert response.status_code == 200
    body = response.json()
    assert body["decision"] == "rejected"
    assert body["status"] == "escalated"

    async with session_factory() as session:
        incident = await session.get(Incident, "incident-hitl")
        run = await session.get(RemediationRun, "run-hitl")
    assert incident is not None and incident.failure_reason == "Patch is too broad"
    assert run is not None and run.failure_reason == "Patch is too broad"


@pytest.mark.asyncio
async def test_reject_without_reason_uses_default(
    client: httpx.AsyncClient,
    session_factory: SessionFactory,
) -> None:
    await _seed(session_factory, pr_url=None)

    response = await client.post("/api/v1/incidents/incident-hitl/reject", json={})

    assert response.status_code == 200
    async with session_factory() as session:
        run = await session.get(RemediationRun, "run-hitl")
    assert run is not None
    assert run.failure_reason == "Rejected by human reviewer"


@pytest.mark.asyncio
async def test_decision_rejects_run_not_awaiting_approval(
    client: httpx.AsyncClient,
    session_factory: SessionFactory,
) -> None:
    await _seed(session_factory, run_status="verifying")

    response = await client.post(
        "/api/v1/incidents/incident-hitl/approve", json={}
    )

    assert response.status_code == 409
    assert "not awaiting human approval" in response.json()["detail"]


@pytest.mark.asyncio
async def test_decision_returns_404_for_missing_incident(
    client: httpx.AsyncClient,
) -> None:
    response = await client.post("/api/v1/incidents/missing/approve", json={})
    assert response.status_code == 404


@pytest.mark.asyncio
async def test_reject_with_pr_without_token_reports_close_failure(
    client: httpx.AsyncClient,
    session_factory: SessionFactory,
) -> None:
    await _seed(session_factory)

    response = await client.post("/api/v1/incidents/incident-hitl/reject", json={})

    assert response.status_code == 200
    body = response.json()
    assert body["pr_closed"] is False
    assert "could not be closed" in body["message"]
