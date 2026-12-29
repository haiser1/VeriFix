from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.api.stream import _trace_stream
from app.db import SessionFactory
from app.models import Incident, RemediationEvent, RemediationRun


def _event(
    event_id: str,
    run_id: str,
    incident_id: str,
    *,
    offset: int = 0,
) -> RemediationEvent:
    return RemediationEvent(
        event_id=event_id,
        run_id=run_id,
        incident_id=incident_id,
        node="verifier",
        event_type="node_end",
        message=f"event {event_id}",
        attempt=1,
        data={"confidence": 0.95},
        timestamp=datetime.now(UTC) + timedelta(seconds=offset),
    )


async def _seed(
    factory: async_sessionmaker[AsyncSession],
    *,
    incident_id: str = "incident-stream",
    run_id: str = "run-stream",
    run_status: str = "resolved",
    event_ids: tuple[str, ...] = ("evt-1", "evt-2"),
) -> None:
    async with factory() as session:
        session.add(
            Incident(
                incident_id=incident_id,
                fingerprint=f"fingerprint-{incident_id}",
                source="sentry",
                exception_type="TypeError",
                error_summary="NoneType",
                repo_url="https://github.com/example/repo",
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
                confidence_score=0.95,
            )
        )
        for index, event_id in enumerate(event_ids):
            session.add(_event(event_id, run_id, incident_id, offset=index))
        await session.commit()


@pytest.mark.asyncio
async def test_stream_replays_events_and_finishes_terminal_run(
    client: httpx.AsyncClient,
    session_factory: SessionFactory,
) -> None:
    factory = session_factory
    await _seed(factory)

    response = await client.get(
        "/api/v1/incidents/incident-stream/stream",
        params={"run_id": "run-stream"},
    )

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/event-stream")
    body = response.text
    assert "id: evt-1" in body
    assert "id: evt-2" in body
    assert "event: trace" in body
    assert "event: status" in body
    status_frame = next(frame for frame in body.split("\n\n") if "event: status" in frame)
    assert '"run_id":"run-stream"' in status_frame
    assert '"status":"resolved"' in status_frame
    assert '"queue_max_concurrent":2' in status_frame
    assert "event: done" in body
    assert '"run_id":"run-stream"' in body


@pytest.mark.asyncio
async def test_stream_honours_last_event_id(
    client: httpx.AsyncClient,
    session_factory: SessionFactory,
) -> None:
    await _seed(session_factory)

    response = await client.get(
        "/api/v1/incidents/incident-stream/stream",
        params={"run_id": "run-stream"},
        headers={"Last-Event-ID": "evt-1"},
    )

    assert response.status_code == 200
    assert "id: evt-1" not in response.text
    assert "id: evt-2" in response.text


@pytest.mark.asyncio
async def test_stream_returns_404_for_missing_incident_or_run(
    client: httpx.AsyncClient,
    session_factory: SessionFactory,
) -> None:
    response = await client.get("/api/v1/incidents/missing/stream")
    assert response.status_code == 404

    await _seed(session_factory)
    response = await client.get(
        "/api/v1/incidents/incident-stream/stream",
        params={"run_id": "wrong-run"},
    )
    assert response.status_code == 404


@pytest.mark.asyncio
async def test_stream_falls_back_to_database_polling(
    session_factory: SessionFactory,
) -> None:
    factory = session_factory
    await _seed(factory, run_status="running", event_ids=())

    async def publish_late() -> None:
        await asyncio.sleep(0.1)
        async with factory() as session:
            session.add(_event("evt-live", "run-stream", "incident-stream"))
            run = await session.get(RemediationRun, "run-stream")
            assert run is not None
            run.status = "resolved"
            incident = await session.get(Incident, "incident-stream")
            assert incident is not None
            incident.status = "resolved"
            await session.commit()

    producer = asyncio.create_task(publish_late())
    stream = _trace_stream(
        factory=factory,
        redis=None,
        incident_id="incident-stream",
        run_id="run-stream",
        cursor=None,
    )
    try:
        frames = [await asyncio.wait_for(stream.__anext__(), timeout=3)]
        while len(frames) < 4:
            frames.append(await asyncio.wait_for(stream.__anext__(), timeout=3))
    finally:
        await stream.aclose()
        await producer

    status_frames = [frame for frame in frames if "event: status" in frame]
    assert any('"status":"running"' in frame for frame in status_frames)
    assert any('"status":"resolved"' in frame for frame in status_frames)
    assert any("id: evt-live" in frame for frame in frames)
    assert "event: done" in frames[-1]
