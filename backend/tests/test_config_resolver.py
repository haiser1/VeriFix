from __future__ import annotations

import logging
from typing import Any
from uuid import UUID

import httpx
import pytest
from cryptography.fernet import Fernet
from pydantic import SecretStr
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.config import Settings
from app.core.config_resolver import resolve_project_config
from app.core.security import (
    InvalidEncryptionKeyError,
    SecretDecryptionError,
    configure_encryption,
    decrypt_secret,
    encrypt_secret,
    is_masked,
    mask_secret,
)
from app.models import ProjectIntegration

INTEGRATIONS_URL = "/api/v1/integrations"


@pytest.fixture
def stable_encryption_key(test_app: Any) -> str:
    key = Fernet.generate_key().decode("ascii")
    configure_encryption(Settings(verifix_encryption_key=key))
    return key


def _env_settings(key: str, **overrides: Any) -> Settings:
    values: dict[str, Any] = {
        "verifix_encryption_key": key,
        "default_repo_url": "env/fallback",
        "github_token": SecretStr("env-github-token"),
        "github_pr_base_branch": "env-main",
        "webhook_api_key": "env-webhook-secret",
        "observability_provider": "sentry",
        "observability_api_url": "https://sentry.env.example.com",
        "observability_token": SecretStr("env-observability-token"),
        "llm_provider": "anthropic",
        "llm_model": "claude-env",
        "llm_api_key": SecretStr("env-llm-key"),
    }
    values.update(overrides)
    return Settings(**values)


async def _add_integration(
    session_factory: async_sessionmaker[AsyncSession],
    **fields: Any,
) -> UUID:
    async with session_factory() as session:
        record = ProjectIntegration(**fields)
        session.add(record)
        await session.commit()
        await session.refresh(record)
        return record.id


def _api_payload() -> dict[str, str]:
    return {
        "name": "Acme production",
        "repo_url": "https://github.com/acme/widgets.git",
        "default_branch": "develop",
        "github_token": "ghp_real1234567890wxyz",
        "observability_provider": "sentry",
        "observability_api_url": "https://sentry.example.com/api/0/projects/acme/widgets/",
        "observability_token": "obs_real1234567890abcd",
        "webhook_secret": "hook_real1234567890efgh",
        "llm_provider": "openai",
        "llm_model": "gpt-4.1-mini",
        "llm_api_key": "sk-real1234567890ijkl",
    }


def test_encryption_round_trip_and_masking(stable_encryption_key: str) -> None:
    plaintext = "ghp_1234567890abcdef"

    ciphertext = encrypt_secret(plaintext)

    assert ciphertext != plaintext
    assert decrypt_secret(ciphertext) == plaintext
    masked = mask_secret(plaintext)
    assert masked == "ghp_••••••••cdef"
    assert is_masked(masked)
    assert mask_secret(masked) == masked
    assert mask_secret("short") == "••••••••"
    assert mask_secret(None) == ""
    assert decrypt_secret("") == ""
    with pytest.raises(SecretDecryptionError):
        decrypt_secret("not-a-fernet-token")


def test_empty_key_generates_ephemeral_key(
    caplog: pytest.LogCaptureFixture,
) -> None:
    with caplog.at_level(logging.WARNING, logger="app.core.security"):
        configure_encryption(Settings(verifix_encryption_key=""))

    ciphertext = encrypt_secret("ephemeral-secret")
    assert decrypt_secret(ciphertext) == "ephemeral-secret"
    assert "ephemeral" in caplog.text


def test_invalid_key_is_rejected() -> None:
    with pytest.raises(InvalidEncryptionKeyError):
        configure_encryption(
            Settings(verifix_encryption_key="not-a-valid-fernet-key")
        )


@pytest.mark.asyncio
async def test_database_values_take_precedence(
    session_factory: async_sessionmaker[AsyncSession],
    stable_encryption_key: str,
) -> None:
    await _add_integration(
        session_factory,
        name="Acme",
        repo_url="acme/widgets",
        default_branch="develop",
        encrypted_github_token=encrypt_secret("db-github-token"),
        observability_provider="otel",
        observability_api_url="https://otel.acme.example.com",
        encrypted_observability_token=encrypt_secret("db-observability-token"),
        encrypted_webhook_secret=encrypt_secret("db-webhook-secret"),
        llm_provider="openai",
        llm_model="gpt-4.1-mini",
        encrypted_llm_api_key=encrypt_secret("db-llm-key"),
    )
    env = _env_settings(stable_encryption_key)

    async with session_factory() as session:
        resolved = await resolve_project_config(
            session, "https://github.com/acme/widgets.git", env
        )

    assert resolved.repo_url == "acme/widgets"
    assert resolved.default_branch == "develop"
    assert resolved.github_token == "db-github-token"
    assert resolved.observability_provider == "otel"
    assert resolved.observability_api_url == "https://otel.acme.example.com"
    assert resolved.observability_token == "db-observability-token"
    assert resolved.webhook_secret == "db-webhook-secret"
    assert resolved.llm_provider == "openai"
    assert resolved.llm_model == "gpt-4.1-mini"
    assert resolved.llm_api_key == "db-llm-key"
    assert set(resolved.sources.values()) == {"database"}


@pytest.mark.asyncio
async def test_unknown_repo_hint_falls_back_to_first_active(
    session_factory: async_sessionmaker[AsyncSession],
    stable_encryption_key: str,
) -> None:
    await _add_integration(
        session_factory,
        name="Fallback project",
        repo_url="acme/fallback",
        encrypted_github_token=encrypt_secret("fallback-token"),
    )
    env = _env_settings(stable_encryption_key)

    async with session_factory() as session:
        resolved = await resolve_project_config(
            session, "unknown/repo", env
        )

    assert resolved.repo_url == "acme/fallback"
    assert resolved.github_token == "fallback-token"
    assert resolved.sources["repo_url"] == "database"
    assert resolved.sources["github_token"] == "database"


@pytest.mark.asyncio
async def test_env_fallback_when_no_database_record(
    session_factory: async_sessionmaker[AsyncSession],
    stable_encryption_key: str,
) -> None:
    env = _env_settings(stable_encryption_key)

    async with session_factory() as session:
        resolved = await resolve_project_config(session, None, env)

    assert resolved.repo_url == "env/fallback"
    assert resolved.default_branch == "env-main"
    assert resolved.github_token == "env-github-token"
    assert resolved.observability_provider == "sentry"
    assert resolved.observability_api_url == "https://sentry.env.example.com"
    assert resolved.observability_token == "env-observability-token"
    assert resolved.webhook_secret == "env-webhook-secret"
    assert resolved.llm_provider == "anthropic"
    assert resolved.llm_model == "claude-env"
    assert resolved.llm_api_key == "env-llm-key"
    assert set(resolved.sources.values()) == {"env"}


@pytest.mark.asyncio
async def test_database_record_falls_back_per_missing_field(
    session_factory: async_sessionmaker[AsyncSession],
    stable_encryption_key: str,
) -> None:
    await _add_integration(
        session_factory,
        name="Partial",
        repo_url="acme/partial",
        default_branch="",
        observability_provider="",
    )
    env = _env_settings(stable_encryption_key)

    async with session_factory() as session:
        resolved = await resolve_project_config(session, "acme/partial", env)

    assert resolved.repo_url == "acme/partial"
    assert resolved.sources["repo_url"] == "database"
    assert resolved.default_branch == "env-main"
    assert resolved.sources["default_branch"] == "env"
    assert resolved.github_token == "env-github-token"
    assert resolved.sources["github_token"] == "env"
    assert resolved.observability_provider == "sentry"
    assert resolved.sources["observability_provider"] == "env"


@pytest.mark.asyncio
async def test_webhook_verification_uses_resolved_database_secret(
    client: httpx.AsyncClient,
    session_factory: async_sessionmaker[AsyncSession],
    stable_encryption_key: str,
    sentry_payload: dict[str, Any],
) -> None:
    await _add_integration(
        session_factory,
        name="Webhook project",
        repo_url="acme/widgets",
        encrypted_webhook_secret=encrypt_secret("db-webhook-secret"),
    )

    accepted = await client.post(
        "/api/v1/webhooks/ingest",
        json=sentry_payload,
        headers={
            "X-API-Key": "db-webhook-secret",
            "X-Verifix-Repo": "https://github.com/acme/widgets.git",
        },
    )
    rejected = await client.post(
        "/api/v1/webhooks/ingest",
        json=sentry_payload,
        headers={
            "X-API-Key": "wrong-secret",
            "X-Verifix-Repo": "https://github.com/acme/widgets.git",
        },
    )

    assert accepted.status_code == 202, accepted.text
    assert rejected.status_code == 401


@pytest.mark.asyncio
async def test_api_masks_secrets_and_retains_masks_on_update(
    client: httpx.AsyncClient,
    session_factory: async_sessionmaker[AsyncSession],
    stable_encryption_key: str,
) -> None:
    payload = _api_payload()
    raw_secrets = [
        payload["github_token"],
        payload["observability_token"],
        payload["webhook_secret"],
        payload["llm_api_key"],
    ]

    created = await client.post(INTEGRATIONS_URL, json=payload)

    assert created.status_code == 201, created.text
    body = created.json()
    assert body["repo_url"] == "acme/widgets"
    assert body["github_token"] == mask_secret(payload["github_token"])
    assert body["observability_token"] == mask_secret(
        payload["observability_token"]
    )
    assert body["webhook_secret"] == mask_secret(payload["webhook_secret"])
    assert body["llm_api_key"] == mask_secret(payload["llm_api_key"])
    assert body["sources"]["github_token"] == "database"
    for secret in raw_secrets:
        assert secret not in created.text

    integration_id = UUID(body["id"])
    async with session_factory() as session:
        record = await session.get(ProjectIntegration, integration_id)
        assert record is not None
        assert decrypt_secret(record.encrypted_github_token or "") == raw_secrets[0]
        assert decrypt_secret(record.encrypted_webhook_secret or "") == raw_secrets[2]

    listed = await client.get(INTEGRATIONS_URL)

    assert listed.status_code == 200
    assert listed.json()[0]["github_token"] == body["github_token"]
    for secret in raw_secrets:
        assert secret not in listed.text

    retained = await client.put(
        f"{INTEGRATIONS_URL}/{integration_id}",
        json={
            "github_token": body["github_token"],
            "observability_token": body["observability_token"],
            "webhook_secret": body["webhook_secret"],
            "llm_api_key": body["llm_api_key"],
        },
    )

    assert retained.status_code == 200, retained.text
    async with session_factory() as session:
        record = await session.get(ProjectIntegration, integration_id)
        assert record is not None
        assert decrypt_secret(record.encrypted_github_token or "") == raw_secrets[0]
        assert decrypt_secret(record.encrypted_observability_token or "") == raw_secrets[1]
        assert decrypt_secret(record.encrypted_webhook_secret or "") == raw_secrets[2]
        assert decrypt_secret(record.encrypted_llm_api_key or "") == raw_secrets[3]

    new_token = "ghp_newtoken1234567890mnop"
    replaced = await client.put(
        f"{INTEGRATIONS_URL}/{integration_id}",
        json={"github_token": new_token},
    )

    assert replaced.status_code == 200, replaced.text
    assert replaced.json()["github_token"] == mask_secret(new_token)
    async with session_factory() as session:
        record = await session.get(ProjectIntegration, integration_id)
        assert record is not None
        assert decrypt_secret(record.encrypted_github_token or "") == new_token


@pytest.mark.asyncio
async def test_api_connection_test_uses_resolved_secrets(
    client: httpx.AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
    stable_encryption_key: str,
) -> None:
    payload = _api_payload()
    created = await client.post(INTEGRATIONS_URL, json=payload)
    assert created.status_code == 201, created.text
    integration_id = created.json()["id"]

    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if request.url.host == "api.github.com":
            return httpx.Response(200, json={"full_name": "acme/widgets"})
        return httpx.Response(200, json={"ok": True})

    mock_client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    monkeypatch.setattr(
        "app.api.integrations._make_http_client", lambda: mock_client
    )

    response = await client.post(
        f"{INTEGRATIONS_URL}/test",
        json={"integration_id": integration_id},
    )

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["repo_url"] == "acme/widgets"
    assert body["github_ok"] is True
    assert body["observability_ok"] is True
    assert body["github_status_code"] == 200
    assert body["observability_status_code"] == 200
    assert body["sources"]["github_token"] == "database"

    github_requests = [request for request in seen if request.url.host == "api.github.com"]
    observability_requests = [
        request for request in seen if request.url.host == "sentry.example.com"
    ]
    assert len(github_requests) == 1
    assert len(observability_requests) == 1
    assert github_requests[0].url.path == "/repos/acme/widgets"
    assert (
        github_requests[0].headers["authorization"]
        == f"Bearer {payload['github_token']}"
    )
    assert (
        observability_requests[0].headers["authorization"]
        == f"Bearer {payload['observability_token']}"
    )
