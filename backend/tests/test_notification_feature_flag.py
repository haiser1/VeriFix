"""Outbound notification feature flag: hidden by default, opt-in when enabled."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import FastAPI

from app.agents.common import AgentServices
from app.agents.escalation import EscalationAgent
from app.config import Settings
from app.core.auth import create_session_token
from app.core.config_resolver import ResolvedNotificationConfig, ResolvedProjectConfig
from app.core.notifications import dispatch_notification
from app.db import SessionFactory
from app.models import User
from app.tools.git_ops import GitOps
from tests.helpers_phase3 import FakeLLM, FakeSandbox, RecordingPublisher, phase3_settings


@pytest.mark.asyncio
async def test_notification_endpoints_hidden_by_default(
    client: httpx.AsyncClient,
    test_app: FastAPI,
) -> None:
    assert test_app.state.settings.enable_notification_integrations is False

    payload = {
        "name": "Slack",
        "provider": "slack",
        "webhook_url": "https://hooks.example/x",
    }
    assert (await client.get("/api/v1/integrations/notifications")).status_code == 404
    assert (
        await client.post("/api/v1/integrations/notifications", json=payload)
    ).status_code == 404
    assert (
        await client.post(
            "/api/v1/integrations/notifications/00000000-0000-0000-0000-000000000000/test"
        )
    ).status_code == 404

    created = await client.get("/api/v1/auth/me")
    assert created.status_code == 401


@pytest.mark.asyncio
async def test_notification_endpoints_work_when_flag_enabled(
    client: httpx.AsyncClient,
    test_app: FastAPI,
) -> None:
    test_app.state.settings.enable_notification_integrations = True
    payload = {
        "name": "Slack",
        "provider": "slack",
        "webhook_url": "https://hooks.example/x",
    }
    created = await client.post("/api/v1/integrations/notifications", json=payload)
    assert created.status_code == 201
    notif_id = created.json()["id"]

    listed = await client.get("/api/v1/integrations/notifications")
    assert listed.status_code == 200
    assert [item["id"] for item in listed.json()] == [notif_id]

    fetched = await client.get(f"/api/v1/integrations/notifications/{notif_id}")
    assert fetched.status_code == 200

    updated = await client.put(
        f"/api/v1/integrations/notifications/{notif_id}",
        json={"name": "Slack 2", "provider": "slack"},
    )
    assert updated.status_code == 200
    assert updated.json()["name"] == "Slack 2"

    deleted = await client.delete(f"/api/v1/integrations/notifications/{notif_id}")
    assert deleted.status_code == 204


@pytest.mark.asyncio
async def test_inbound_webhooks_remain_available_with_flag_off(
    client: httpx.AsyncClient,
    test_app: FastAPI,
    sentry_payload: dict[str, Any],
) -> None:
    assert test_app.state.settings.enable_notification_integrations is False
    response = await client.post("/api/v1/webhooks/ingest", json=sentry_payload)
    assert response.status_code == 202

    paths = test_app.openapi()["paths"]
    assert "/api/v1/webhooks/sentry" in paths
    assert "/api/v1/integrations/github/install-url" in paths


@pytest.mark.asyncio
async def test_dispatch_is_noop_when_flag_off(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = Settings(enable_notification_integrations=False)
    config = ResolvedProjectConfig(
        notification=ResolvedNotificationConfig(
            provider="slack", webhook_url="https://hooks.example/x"
        )
    )

    def _boom(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("outbound HTTP call attempted with flag off")

    monkeypatch.setattr("app.core.notifications.httpx.AsyncClient", _boom)
    assert await dispatch_notification(settings, config=config, message="hi") is False


@pytest.mark.asyncio
async def test_escalation_agent_does_not_fail_with_flag_off(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = phase3_settings(tmp_path, enable_notification_integrations=False)
    config = ResolvedProjectConfig(
        notification=ResolvedNotificationConfig(
            provider="slack", webhook_url="https://hooks.example/x"
        )
    )
    services = AgentServices(
        settings=settings,
        config=config,
        llm=FakeLLM([]),
        publisher=RecordingPublisher(),
        git=GitOps(settings),
        sandbox=FakeSandbox([]),
    )
    monkeypatch.setattr(
        "app.core.notifications.httpx.AsyncClient",
        lambda *a, **k: (_ for _ in ()).throw(AssertionError("outbound call")),
    )
    update = await EscalationAgent(services)(
        {"incident_id": "incident-1", "attempt_count": 1, "failure_reason": "Unsafe patch"}
    )
    assert update["status"] == "escalated"
    assert update["trace_events"][0].event_type == "node_end"


@pytest.mark.asyncio
async def test_auth_me_exposes_notification_capability(
    client: httpx.AsyncClient,
    test_app: FastAPI,
    session_factory: SessionFactory,
) -> None:
    async with session_factory() as session:
        user = User(github_user_id=987654321, github_username="flag-tester")
        session.add(user)
        await session.commit()
        user_id = user.id

    settings: Settings = test_app.state.settings
    token = create_session_token(user_id, None, settings)
    headers = {"Authorization": f"Bearer {token}"}

    disabled = await client.get("/api/v1/auth/me", headers=headers)
    assert disabled.status_code == 200
    assert disabled.json()["notifications_enabled"] is False

    settings.enable_notification_integrations = True
    enabled = await client.get("/api/v1/auth/me", headers=headers)
    assert enabled.status_code == 200
    assert enabled.json()["notifications_enabled"] is True
