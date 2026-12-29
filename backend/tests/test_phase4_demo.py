from __future__ import annotations

from uuid import uuid4

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.db import SessionFactory
from app.models import Incident, Project

REPO_URL = "https://github.com/example/repo"


class FakeRemediationService:
    def __init__(self) -> None:
        self.enqueued: list[str] = []
        self.ran: list[tuple[str, str | None]] = []

    async def enqueue(self, incident_id: str) -> str:
        self.enqueued.append(incident_id)
        return "run-demo"

    async def run(self, incident_id: str, run_id: str | None = None) -> None:
        self.ran.append((incident_id, run_id))


@pytest.mark.asyncio
async def test_demo_is_disabled_by_default(client: httpx.AsyncClient) -> None:
    response = await client.post(
        "/api/v1/demo/simulate",
        json={"scenario": "promo", "repo_url": REPO_URL},
    )
    assert response.status_code == 404


@pytest.mark.asyncio
async def test_demo_ingests_then_dedupes(
    client: httpx.AsyncClient,
    test_app: FastAPI,
    session_factory: SessionFactory,
) -> None:
    test_app.state.settings.enable_demo_endpoints = True

    first = await client.post(
        "/api/v1/demo/simulate",
        json={"scenario": "promo", "repo_url": REPO_URL, "auto_start": False},
    )
    second = await client.post(
        "/api/v1/demo/simulate",
        json={"scenario": "promo", "repo_url": REPO_URL, "auto_start": False},
    )

    assert first.status_code == 202
    assert second.status_code == 202
    first_body = first.json()
    second_body = second.json()
    assert first_body["ingest_status"] == "accepted"
    assert second_body["ingest_status"] == "duplicate"
    assert second_body["incident_id"] == first_body["incident_id"]
    assert second_body["occurrence_count"] == 2
    assert first_body["status"] == "ingested"
    assert first_body["run_id"] is None

    await _assert_incident(session_factory, first_body["incident_id"])


@pytest.mark.asyncio
async def test_demo_requires_configured_repo(
    client: httpx.AsyncClient,
    test_app: FastAPI,
) -> None:
    test_app.state.settings.enable_demo_endpoints = True
    response = await client.post(
        "/api/v1/demo/simulate",
        json={"scenario": "promo", "auto_start": False},
    )
    assert response.status_code == 422
    assert "No repository" in response.json()["detail"]


@pytest.mark.asyncio
async def test_demo_falls_back_to_latest_active_project(
    client: httpx.AsyncClient,
    test_app: FastAPI,
    session_factory: SessionFactory,
) -> None:
    test_app.state.settings.enable_demo_endpoints = True
    async with session_factory() as session:
        session.add(
            Project(
                name="latest-demo",
                repo_url="example/repo",
                service_name="orders-api",
            )
        )
        await session.commit()

    response = await client.post(
        "/api/v1/demo/simulate",
        json={"scenario": "promo", "auto_start": False},
    )

    assert response.status_code == 202
    await _assert_incident(session_factory, response.json()["incident_id"])


@pytest.mark.asyncio
async def test_demo_uses_explicit_project(
    client: httpx.AsyncClient,
    test_app: FastAPI,
    session_factory: SessionFactory,
) -> None:
    test_app.state.settings.enable_demo_endpoints = True
    async with session_factory() as session:
        project = Project(
            name="billing-api",
            repo_url="example/billing",
            service_name="billing-api",
        )
        session.add(project)
        await session.commit()
        project_id = project.id

    response = await client.post(
        "/api/v1/demo/simulate",
        json={
            "scenario": "promo",
            "project_id": str(project_id),
            "auto_start": False,
        },
    )

    assert response.status_code == 202
    incident_id = response.json()["incident_id"]
    async with session_factory() as session:
        incident = await session.get(Incident, incident_id)
    assert incident is not None
    assert incident.repo_url == "example/billing"
    assert incident.service_name == "billing-api"

    listed = await client.get("/api/v1/incidents", params={"project_id": str(project_id)})
    assert listed.status_code == 200
    assert listed.json()["total"] == 1
    assert listed.json()["items"][0]["incident_id"] == incident_id

    missing = await client.post(
        "/api/v1/demo/simulate",
        json={
            "scenario": "promo",
            "project_id": str(uuid4()),
            "auto_start": False,
        },
    )
    assert missing.status_code == 404


@pytest.mark.asyncio
async def test_demo_rejects_invalid_repo(
    client: httpx.AsyncClient,
    test_app: FastAPI,
) -> None:
    test_app.state.settings.enable_demo_endpoints = True
    response = await client.post(
        "/api/v1/demo/simulate",
        json={"repo_url": "https://gitlab.com/example/repo", "auto_start": False},
    )
    assert response.status_code == 422


@pytest.mark.asyncio
async def test_demo_auto_starts_remediation(
    client: httpx.AsyncClient,
    test_app: FastAPI,
) -> None:
    test_app.state.settings.enable_demo_endpoints = True
    service = FakeRemediationService()
    test_app.state.remediation_service = service

    response = await client.post(
        "/api/v1/demo/simulate",
        json={"scenario": "fx", "repo_url": REPO_URL, "auto_start": True},
    )

    assert response.status_code == 202
    body = response.json()
    assert body["status"] == "queued"
    assert body["run_id"] == "run-demo"
    assert service.enqueued == [body["incident_id"]]
    queued = await test_app.state.remediation_queue.entries()
    assert [(work.incident_id, work.run_id) for work in queued] == [
        (body["incident_id"], "run-demo")
    ]
    assert service.ran == []


@pytest.mark.asyncio
async def test_demo_simulate_pins_the_incident_to_the_buggy_commit(
    client: httpx.AsyncClient,
    test_app: FastAPI,
    session_factory: SessionFactory,
) -> None:
    """A simulated incident must clone the commit that still has the bug."""
    from app.api.workspaces import DEMO_BASE_COMMIT

    test_app.state.settings.enable_demo_endpoints = True
    test_app.state.remediation_service = FakeRemediationService()

    response = await client.post(
        "/api/v1/demo/simulate",
        json={"scenario": "fx", "repo_url": REPO_URL, "auto_start": False},
    )

    assert response.status_code == 202, response.text
    incident_id = response.json()["incident_id"]
    async with session_factory() as session:
        incident = await session.get(Incident, incident_id)

    assert incident is not None
    assert incident.base_commit == DEMO_BASE_COMMIT


def test_demo_payloads_match_seeded_scenarios() -> None:
    from app.api.demo import build_demo_payload

    for scenario in ("promo", "fx", "inventory"):
        payload = build_demo_payload(scenario)
        event = payload["data"]["event"]
        assert event["tags"]["verifix_demo"] == "true"
        frames = event["exception"]["values"][0]["stacktrace"]["frames"]
        assert frames
        assert all(frame["filename"].startswith("app/") for frame in frames)


async def _assert_incident(
    factory: async_sessionmaker[AsyncSession],
    incident_id: str,
) -> None:
    async with factory() as session:
        incident = await session.get(Incident, incident_id)
    assert incident is not None
    assert incident.repo_url == "example/repo"
    assert incident.exception_type == "TypeError"
    assert incident.service_name == "orders-api"
