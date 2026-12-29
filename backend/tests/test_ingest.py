from __future__ import annotations

import json
from typing import Any

import httpx
from sqlalchemy import select

from app.db import SessionFactory
from app.ingestion.deduplicator import compute_fingerprint
from app.ingestion.parsers import parse_payload
from app.ingestion.scrubber import scrub_json
from app.models import Incident, Project
from tests.conftest import SENTRY_SECRETS

INGEST_URL = "/api/v1/webhooks/ingest"


class FakeRemediationService:
    def __init__(self) -> None:
        self.enqueued: list[str] = []
        self.ran: list[tuple[str, str | None]] = []

    async def enqueue(self, incident_id: str) -> str:
        self.enqueued.append(incident_id)
        return "run-auto"

    async def run(self, incident_id: str, run_id: str | None = None) -> None:
        self.ran.append((incident_id, run_id))


async def test_ten_identical_webhooks_create_one_incident(
    client: httpx.AsyncClient,
    sentry_payload: dict[str, Any],
    session_factory: SessionFactory,
) -> None:
    responses = []
    for _ in range(10):
        response = await client.post(INGEST_URL, json=sentry_payload)
        responses.append(response)

    assert responses[0].status_code == 202
    assert all(response.status_code == 200 for response in responses[1:])

    bodies = [response.json() for response in responses]
    assert len({body["incident_id"] for body in bodies}) == 1
    assert [body["occurrence_count"] for body in bodies] == list(range(1, 11))
    assert bodies[-1]["status"] == "duplicate"

    async with session_factory() as session:
        incidents = (await session.execute(select(Incident))).scalars().all()

    assert len(incidents) == 1
    incident = incidents[0]
    assert incident.occurrence_count == 10

    stored = json.dumps(incident.scrubbed_payload)
    stored_fields = json.dumps(
        {
            "error_summary": incident.error_summary,
            "stack_trace": incident.stack_trace,
            "top_frames": incident.top_frames,
        }
    )
    for secret in SENTRY_SECRETS.values():
        assert secret not in stored
        assert secret not in stored_fields
    assert "[REDACTED" in stored


async def test_webhook_auto_remediates_accepted_incidents_by_default(
    client: httpx.AsyncClient,
    test_app: Any,
    sentry_payload: dict[str, Any],
) -> None:
    service = FakeRemediationService()
    test_app.state.remediation_service = service

    first = await client.post(INGEST_URL, json=sentry_payload)
    second = await client.post(INGEST_URL, json=sentry_payload)

    assert first.status_code == 202
    assert second.json()["status"] == "duplicate"
    assert service.enqueued == [first.json()["incident_id"]]
    queued = await test_app.state.remediation_queue.entries()
    assert [(work.incident_id, work.run_id) for work in queued] == [
        (first.json()["incident_id"], "run-auto")
    ]
    assert service.ran == []


async def test_webhook_query_service_name_maps_to_project_service(
    client: httpx.AsyncClient,
    sentry_payload: dict[str, Any],
    session_factory: SessionFactory,
) -> None:
    async with session_factory() as session:
        session.add(
            Project(
                name="ambar",
                repo_url="example/ambar",
                service_name="ambar",
                auto_remediate=False,
            )
        )
        await session.commit()
    sentry_payload["data"]["event"]["tags"] = {}

    response = await client.post(
        f"{INGEST_URL}?service_name=ambar",
        json=sentry_payload,
    )

    assert response.status_code == 202
    async with session_factory() as session:
        incident = await session.get(Incident, response.json()["incident_id"])
    assert incident is not None
    assert incident.service_name == "ambar"
    assert incident.repo_url == "example/ambar"


async def test_webhook_respects_project_auto_remediate_disabled(
    client: httpx.AsyncClient,
    test_app: Any,
    sentry_payload: dict[str, Any],
    session_factory: SessionFactory,
) -> None:
    async with session_factory() as session:
        session.add(
            Project(
                name="manual-only",
                repo_url="example/orders-api",
                service_name="orders-api",
                auto_remediate=False,
            )
        )
        await session.commit()
    service = FakeRemediationService()
    test_app.state.remediation_service = service

    response = await client.post(INGEST_URL, json=sentry_payload)

    assert response.status_code == 202
    assert service.enqueued == []
    assert service.ran == []


async def test_distinct_errors_create_distinct_incidents(
    client: httpx.AsyncClient,
    sentry_payload: dict[str, Any],
    session_factory: SessionFactory,
) -> None:
    first = await client.post(INGEST_URL, json=sentry_payload)
    other_payload = json.loads(json.dumps(sentry_payload))
    other_payload["data"]["event"]["exception"]["values"][0]["type"] = "KeyError"
    second = await client.post(INGEST_URL, json=other_payload)

    assert first.status_code == 202
    assert second.status_code == 202
    assert first.json()["fingerprint"] != second.json()["fingerprint"]

    async with session_factory() as session:
        incidents = (await session.execute(select(Incident))).scalars().all()
    assert len(incidents) == 2


async def test_cross_source_events_share_fingerprint(
    client: httpx.AsyncClient,
    sentry_payload: dict[str, Any],
    otel_payload: dict[str, Any],
) -> None:
    sentry_draft = parse_payload(scrub_json(sentry_payload))
    otel_draft = parse_payload(otel_payload)
    assert compute_fingerprint(
        sentry_draft.exception_type, sentry_draft.frames, sentry_draft.culprit
    ) == compute_fingerprint(otel_draft.exception_type, otel_draft.frames, otel_draft.culprit)

    first = await client.post(INGEST_URL, json=sentry_payload)
    second = await client.post(INGEST_URL, json=otel_payload)

    assert first.status_code == 202
    assert second.status_code == 200
    assert first.json()["incident_id"] == second.json()["incident_id"]
    assert second.json()["occurrence_count"] == 2


async def test_rejects_unrecognized_payload(client: httpx.AsyncClient) -> None:
    response = await client.post(INGEST_URL, json={"hello": "world"})
    assert response.status_code == 422


async def test_lists_incidents(
    client: httpx.AsyncClient,
    sentry_payload: dict[str, Any],
) -> None:
    created = await client.post(INGEST_URL, json=sentry_payload)
    incident_id = created.json()["incident_id"]

    listing = await client.get("/api/v1/incidents")
    assert listing.status_code == 200
    body = listing.json()
    assert body["total"] == 1
    assert body["items"][0]["incident_id"] == incident_id
    assert body["items"][0]["status"] == "triaging"

    detail = await client.get(f"/api/v1/incidents/{incident_id}")
    assert detail.status_code == 200
    assert detail.json()["service_name"] == "orders-api"

    missing = await client.get("/api/v1/incidents/does-not-exist")
    assert missing.status_code == 404


async def test_health_endpoint(client: httpx.AsyncClient) -> None:
    response = await client.get("/healthz")
    assert response.status_code == 200
    assert response.json() == {"status": "ok", "database": "up", "redis": "up"}
