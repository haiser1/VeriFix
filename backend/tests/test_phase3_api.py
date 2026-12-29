from __future__ import annotations

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.models import Incident


class _FakeRemediationService:
    def __init__(self) -> None:
        self.started: list[str] = []

    async def enqueue(self, incident_id: str) -> str:
        return f"run-{incident_id}"

    async def run(self, incident_id: str, run_id: str | None = None) -> None:
        self.started.append(incident_id)


async def _add_incident(
    session_factory: async_sessionmaker[AsyncSession],
    incident_id: str,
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
            )
        )
        await session.commit()


@pytest.mark.asyncio
async def test_remediation_endpoint_queues_background_run(
    client: httpx.AsyncClient,
    test_app: FastAPI,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    await _add_incident(session_factory, "incident-api")
    service = _FakeRemediationService()
    test_app.state.remediation_service = service

    response = await client.post("/api/v1/incidents/incident-api/remediate")

    assert response.status_code == 202
    assert response.json()["status"] == "queued"
    assert response.json()["incident_id"] == "incident-api"
    # The run is handed to the worker queue instead of running inline, so the
    # request does not hold a database connection for the whole pipeline.
    queued = await test_app.state.remediation_queue.entries()
    assert [(work.incident_id, work.run_id) for work in queued] == [
        ("incident-api", "run-incident-api")
    ]
    assert service.started == []


@pytest.mark.asyncio
async def test_remediation_endpoint_returns_not_found_and_unavailable(
    client: httpx.AsyncClient,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    response = await client.post("/api/v1/incidents/missing/remediate")
    assert response.status_code == 404

    await _add_incident(session_factory, "incident-api")
    response = await client.post("/api/v1/incidents/incident-api/remediate")
    assert response.status_code == 503
