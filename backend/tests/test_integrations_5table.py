from __future__ import annotations

import hashlib
import hmac
import json
from typing import Any
from uuid import UUID

import httpx
import pytest
from cryptography.fernet import Fernet
from fakeredis.aioredis import FakeRedis

from app.config import Settings
from app.core.config_resolver import resolve_project_config
from app.core.security import (
    configure_encryption,
    decrypt_secret,
    encrypt_secret,
    is_masked_or_empty,
    make_secret_hint,
)
from app.db import SessionFactory
from app.main import create_app
from app.models import (
    LlmIntegration,
    Project,
    VcsIntegration,
)


def _settings(**overrides: Any) -> Settings:
    defaults: dict[str, Any] = {
        "verifix_encryption_key": Fernet.generate_key().decode("ascii"),
        "default_repo_url": "env-org/env-repo",
        "github_token": "env-github-token-9999",
        "github_api_url": "https://api.github.com",
        "github_pr_base_branch": "main",
        "observability_provider": "sentry",
        "observability_api_url": "https://sentry.env.local",
        "observability_token": "env-obs-token-8888",
        "webhook_api_key": "env-webhook-secret",
        "llm_provider": "openai",
        "llm_fast_model": "gpt-4o-mini",
        "llm_reasoning_model": "gpt-4o",
        "llm_api_key": "env-llm-key-7777",
    }
    defaults.update(overrides)
    return Settings(**defaults)


def test_security_helpers_hint_and_mask_detection() -> None:
    settings = _settings()
    configure_encryption(settings)

    raw = "ghp_1234567890abcdef9x2a"
    ciphertext = encrypt_secret(raw)
    assert ciphertext != raw
    assert decrypt_secret(ciphertext) == raw

    assert make_secret_hint(raw) == "ghp_••••9x2a"
    assert make_secret_hint("short") == "••••"
    assert make_secret_hint("12345678") == "••••"
    assert make_secret_hint("") == ""

    assert is_masked_or_empty(None) is True
    assert is_masked_or_empty("") is True
    assert is_masked_or_empty("ghp_••••9x2a") is True
    assert is_masked_or_empty("••••") is True
    assert is_masked_or_empty(raw) is False


@pytest.mark.asyncio
async def test_create_4_integrations_link_to_project_and_resolve(
    session_factory: SessionFactory,
) -> None:
    settings = _settings(enable_notification_integrations=True)
    configure_encryption(settings)
    app = create_app(
        settings=settings,
        session_factory=session_factory,
        redis_client=FakeRedis(decode_responses=True),
    )

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        vcs_res = await client.post(
            "/api/v1/integrations/vcs",
            json={
                "name": "Acme GitHub",
                "provider": "github",
                "api_url": "https://api.github.com",
                "token": "ghp_1234567890abcdef9x2a",
            },
        )
        assert vcs_res.status_code == 201
        vcs_id = vcs_res.json()["id"]
        assert vcs_res.json()["token_hint"] == "ghp_••••9x2a"

        obs_res = await client.post(
            "/api/v1/integrations/observability",
            json={
                "name": "Acme Sentry",
                "provider": "sentry",
                "api_url": "https://sentry.acme.dev",
                "logs_url": "https://logs.acme.dev",
                "org_slug": "acme-org",
                "api_token": "sntry_token_123456abcd",
                "webhook_secret": "whsec_super_secret_1234",
            },
        )
        assert obs_res.status_code == 201
        obs_id = obs_res.json()["id"]
        assert obs_res.json()["token_hint"] == "sntr••••abcd"
        assert obs_res.json()["has_webhook_secret"] is True

        llm_res = await client.post(
            "/api/v1/integrations/llm",
            json={
                "name": "Acme Gemini",
                "provider": "gemini",
                "fast_model": "gemini-2.5-flash",
                "reasoning_model": "gemini-2.5-pro",
                "api_key": "AIzaSyTestKey12345678wxyz",
            },
        )
        assert llm_res.status_code == 201
        llm_id = llm_res.json()["id"]
        assert llm_res.json()["api_key_hint"] == "AIza••••wxyz"

        notif_res = await client.post(
            "/api/v1/integrations/notifications",
            json={
                "name": "Acme Slack",
                "provider": "slack",
                "webhook_url": "https://hooks.slack.com/services/T00/B00/XXXX1234",
            },
        )
        assert notif_res.status_code == 201
        notif_id = notif_res.json()["id"]
        assert notif_res.json()["webhook_hint"] == "http••••1234"

        proj_res = await client.post(
            "/api/v1/projects",
            json={
                "name": "Orders Service",
                "repo_url": "https://github.com/acme/orders-api.git",
                "default_branch": "develop",
                "service_name": "orders-api",
                "observability_project_slug": "orders-prod",
                "vcs_integration_id": vcs_id,
                "observability_integration_id": obs_id,
                "llm_integration_id": llm_id,
                "notification_integration_id": notif_id,
                "branch_prefix": "fix/verifix-",
                "confidence_threshold": 0.9,
            },
        )
        assert proj_res.status_code == 201
        project_id = proj_res.json()["id"]
        assert proj_res.json()["repo_url"] == "acme/orders-api"

        status_res = await client.get(f"/api/v1/projects/{project_id}/resolved-status")
        assert status_res.status_code == 200
        status_body = status_res.json()
        assert status_body["sources"] == {
            "project": "database",
            "vcs": "database",
            "observability": "database",
            "llm": "database",
            "notification": "database",
        }
        assert status_body["llm_fast_model"] == "gemini-2.5-flash"
        assert status_body["llm_reasoning_model"] == "gemini-2.5-pro"


@pytest.mark.asyncio
async def test_resolver_matches_repo_url_and_service_name_with_env_fallback(
    session_factory: SessionFactory,
) -> None:
    settings = _settings()
    configure_encryption(settings)

    async with session_factory() as session:
        vcs = VcsIntegration(
            name="DB GitHub",
            provider="github",
            api_url="https://api.github.com",
            encrypted_token=encrypt_secret("db-vcs-token-1234"),
            token_hint=make_secret_hint("db-vcs-token-1234"),
        )
        llm = LlmIntegration(
            name="DB OpenAI",
            provider="openai",
            fast_model="gpt-4.1-mini",
            reasoning_model="gpt-4.1",
            encrypted_api_key=encrypt_secret("db-llm-key-5678"),
            api_key_hint=make_secret_hint("db-llm-key-5678"),
        )
        session.add_all([vcs, llm])
        await session.flush()

        # Project has VCS & LLM from DB, but Observability & Notification are None -> .env fallback
        project = Project(
            name="Billing API",
            repo_url="acme/billing-api",
            service_name="billing-service",
            vcs_integration_id=vcs.id,
            llm_integration_id=llm.id,
            observability_integration_id=None,
            notification_integration_id=None,
        )
        session.add(project)
        await session.commit()

        by_service = await resolve_project_config(
            session, service_name="billing-service", settings=settings
        )
        assert by_service.repo_url == "acme/billing-api"
        assert by_service.auto_remediate is True
        assert by_service.vcs.token == "db-vcs-token-1234"
        assert by_service.llm.fast_model == "gpt-4.1-mini"
        assert by_service.llm.reasoning_model == "gpt-4.1"
        assert by_service.llm.api_key == "db-llm-key-5678"
        assert by_service.observability.api_token == "env-obs-token-8888"
        assert by_service.observability.webhook_secret == "env-webhook-secret"
        assert by_service.notification.webhook_url is None
        assert by_service.sources == {
            "project": "database",
            "vcs": "database",
            "observability": "env",
            "llm": "database",
            "notification": "none",
        }

        by_repo = await resolve_project_config(
            session, repo_url="https://github.com/acme/billing-api.git", settings=settings
        )
        assert by_repo.project_id == by_service.project_id
        assert by_repo.service_name == "billing-service"


@pytest.mark.asyncio
async def test_get_endpoints_never_call_decrypt_and_put_preserves_masked_token(
    session_factory: SessionFactory,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = _settings()
    configure_encryption(settings)
    app = create_app(
        settings=settings,
        session_factory=session_factory,
        redis_client=FakeRedis(decode_responses=True),
    )

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        created = await client.post(
            "/api/v1/integrations/vcs",
            json={
                "name": "Prod GitHub",
                "provider": "github",
                "api_url": "https://api.github.com",
                "token": "ghp_original_secret_token_9x2a",
            },
        )
        assert created.status_code == 201
        vcs_id = created.json()["id"]

        # Fail if any GET endpoint attempts to decrypt secrets
        def _forbid_decrypt(_ciphertext: str) -> str:
            raise AssertionError("GET endpoint must not call decrypt_secret")

        monkeypatch.setattr("app.api.integrations.decrypt_secret", _forbid_decrypt)

        list_res = await client.get("/api/v1/integrations/vcs")
        assert list_res.status_code == 200
        assert list_res.json()[0]["token_hint"] == "ghp_••••9x2a"
        assert "ghp_original_secret_token_9x2a" not in list_res.text

        get_res = await client.get(f"/api/v1/integrations/vcs/{vcs_id}")
        assert get_res.status_code == 200
        assert get_res.json()["token_hint"] == "ghp_••••9x2a"

        monkeypatch.undo()

        # PUT with masked token must retain original ciphertext in DB
        put_masked = await client.put(
            f"/api/v1/integrations/vcs/{vcs_id}",
            json={
                "name": "Prod GitHub Renamed",
                "token": "ghp_••••9x2a",
            },
        )
        assert put_masked.status_code == 200
        assert put_masked.json()["name"] == "Prod GitHub Renamed"
        assert put_masked.json()["token_hint"] == "ghp_••••9x2a"

        async with session_factory() as session:
            record = await session.get(VcsIntegration, UUID(vcs_id))
            assert record is not None
            assert record.encrypted_token is not None
            assert decrypt_secret(record.encrypted_token) == "ghp_original_secret_token_9x2a"

        # PUT with new raw token replaces ciphertext & hint
        put_new = await client.put(
            f"/api/v1/integrations/vcs/{vcs_id}",
            json={"token": "ghp_brand_new_secret_token_7777"},
        )
        assert put_new.status_code == 200
        assert put_new.json()["token_hint"] == "ghp_••••7777"

        async with session_factory() as session:
            record = await session.get(VcsIntegration, UUID(vcs_id))
            assert record is not None
            assert record.encrypted_token is not None
            assert decrypt_secret(record.encrypted_token) == "ghp_brand_new_secret_token_7777"


@pytest.mark.asyncio
async def test_connection_tester_updates_status_and_webhook_hmac(
    session_factory: SessionFactory,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = _settings(enable_notification_integrations=True)
    configure_encryption(settings)
    app = create_app(
        settings=settings,
        session_factory=session_factory,
        redis_client=FakeRedis(decode_responses=True),
    )

    async def _fake_probe(
        method: str,
        url: str,
        *,
        headers: dict[str, str] | None = None,
        json_body: dict[str, str] | None = None,
    ) -> tuple[bool, int | None, str]:
        return True, 200, "Connection successful"

    monkeypatch.setattr("app.api.integrations._probe", _fake_probe)

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        obs_res = await client.post(
            "/api/v1/integrations/observability",
            json={
                "name": "Sentry Prod",
                "provider": "sentry",
                "api_url": "https://sentry.example.com",
                "api_token": "sentry_tok_1234567890",
                "webhook_secret": "hmac-secret-key",
            },
        )
        assert obs_res.status_code == 201
        obs_id = obs_res.json()["id"]

        test_res = await client.post(f"/api/v1/integrations/observability/{obs_id}/test")
        assert test_res.status_code == 200
        assert test_res.json()["ok"] is True
        assert test_res.json()["last_test_status"] == "ok"

        notif_res = await client.post(
            "/api/v1/integrations/notifications",
            json={
                "name": "Slack Alerts",
                "provider": "slack",
                "webhook_url": "https://hooks.slack.com/services/T00/B00/XXXX1234",
            },
        )
        assert notif_res.status_code == 201
        notif_id = notif_res.json()["id"]

        notif_test = await client.post(f"/api/v1/integrations/notifications/{notif_id}/test")
        assert notif_test.status_code == 200
        assert notif_test.json()["last_test_status"] == "ok"

        notif_get = await client.get(f"/api/v1/integrations/notifications/{notif_id}")
        assert notif_get.status_code == 200
        assert notif_get.json()["last_test_status"] == "ok"
        assert notif_get.json()["last_tested_at"] is not None

        proj_res = await client.post(
            "/api/v1/projects",
            json={
                "name": "Payments",
                "repo_url": "acme/payments",
                "service_name": "payments-api",
                "observability_integration_id": obs_id,
            },
        )
        assert proj_res.status_code == 201

        payload = {
            "service_name": "payments-api",
            "data": {
                "event": {
                    "event_id": "b" * 32,
                    "platform": "python",
                    "exception": {
                        "values": [
                            {
                                "type": "ValueError",
                                "value": "bad amount",
                                "stacktrace": {
                                    "frames": [
                                        {
                                            "filename": "app/pay.py",
                                            "function": "charge",
                                            "lineno": 12,
                                            "in_app": True,
                                        }
                                    ]
                                },
                            }
                        ]
                    },
                }
            },
        }
        raw_body = json.dumps(payload).encode("utf-8")
        sig = hmac.new(b"hmac-secret-key", raw_body, hashlib.sha256).hexdigest()

        bad_webhook = await client.post(
            "/api/v1/webhooks/ingest",
            content=raw_body,
            headers={
                "Content-Type": "application/json",
                "Sentry-Hook-Signature": "deadbeef",
            },
        )
        assert bad_webhook.status_code == 401

        good_webhook = await client.post(
            "/api/v1/webhooks/ingest",
            content=raw_body,
            headers={
                "Content-Type": "application/json",
                "Sentry-Hook-Signature": sig,
            },
        )
        assert good_webhook.status_code == 202
        assert good_webhook.json()["status"] == "accepted"


@pytest.mark.asyncio
async def test_observability_probe_does_not_duplicate_api_prefix(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.api.integrations import _test_observability

    seen: list[str] = []

    async def _fake_probe(
        method: str,
        url: str,
        *,
        headers: dict[str, str] | None = None,
        json_body: dict[str, str] | None = None,
    ) -> tuple[bool, int | None, str]:
        seen.append(url)
        return True, 200, "Connection successful"

    monkeypatch.setattr("app.api.integrations._probe", _fake_probe)
    await _test_observability("https://sentry.io/api/0", None, "tok")
    await _test_observability("https://sentry.io", None, "tok")
    assert seen == ["https://sentry.io/api/0/", "https://sentry.io/api/0/"]
