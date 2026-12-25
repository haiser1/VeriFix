"""Multi-tenant auth, GitHub App, and Sentry integration coverage."""

from __future__ import annotations

import hashlib
import hmac
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from urllib.parse import parse_qs, urlparse
from uuid import uuid4

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from fakeredis.aioredis import FakeRedis
from fastapi import FastAPI
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from app.config import Settings
from app.core.auth import create_session_token
from app.core.security import decrypt_secret, encrypt_secret
from app.core.tenancy import (
    DEFAULT_WORKSPACE_ID,
    DEFAULT_WORKSPACE_SLUG,
    SYSTEM_USER_ID,
)
from app.db import Base, SessionFactory
from app.db_migrations import upgrade_to_head
from app.integrations.github_app import (
    GitHubAppService,
    generate_app_jwt,
    get_installation_token,
    normalize_private_key,
)
from app.integrations.sentry_app import (
    SentryAppService,
    get_valid_sentry_token,
    sentry_token_provider,
)
from app.models import (
    Incident,
    LlmIntegration,
    NotificationIntegration,
    ObservabilityIntegration,
    Project,
    RemediationEvent,
    RemediationRun,
    SandboxProfile,
    User,
    VcsIntegration,
    Workspace,
    WorkspaceMember,
)
from tests.conftest import make_sentry_payload


def _rsa_private_key() -> str:
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pem = key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    )
    return pem.decode("utf-8")


def _rsa_public_key(private_pem: str) -> str:
    private_key = serialization.load_pem_private_key(private_pem.encode(), password=None)
    return private_key.public_key().public_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PublicFormat.SubjectPublicKeyInfo,
    ).decode("utf-8")


async def _make_workspace(
    session_factory: SessionFactory,
    slug: str,
) -> tuple[SimpleNamespace, SimpleNamespace]:
    async with session_factory() as session:
        user = User(
            github_user_id=abs(hash(slug)) % 1_000_000 + 20_000,
            github_username=f"oauth-{slug}",
        )
        session.add(user)
        await session.flush()
        workspace = Workspace(name=f"{slug} workspace", slug=slug, owner_id=user.id)
        session.add(workspace)
        await session.flush()
        session.add(
            WorkspaceMember(workspace_id=workspace.id, user_id=user.id, role="owner")
        )
        workspace_id = workspace.id
        slug_value = workspace.slug
        user_id = user.id
        username = user.github_username
        await session.commit()
        return (
            SimpleNamespace(id=workspace_id, slug=slug_value),
            SimpleNamespace(id=user_id, github_username=username),
        )


def _headers(
    user: SimpleNamespace, workspace: SimpleNamespace, settings: Settings
) -> dict[str, str]:
    token = create_session_token(user.id, workspace.id, settings)
    return {"Authorization": f"Bearer {token}"}


def test_tenant_schema_contract() -> None:
    for model in (
        Project,
        Incident,
        RemediationEvent,
        RemediationRun,
        VcsIntegration,
        ObservabilityIntegration,
        LlmIntegration,
        NotificationIntegration,
    ):
        column = model.__table__.c.workspace_id
        assert column.nullable is False
        assert column.foreign_keys
    assert SandboxProfile.__table__.c.workspace_id.nullable is True
    assert VcsIntegration.__table__.c.auth_mode.default.arg == "github_app"
    assert ObservabilityIntegration.__table__.c.auth_mode.default.arg == "sentry_app"
    assert "installation_id" in VcsIntegration.__table__.c
    assert "installation_uuid" in ObservabilityIntegration.__table__.c
    assert "org_slug" in ObservabilityIntegration.__table__.c
    assert "encrypted_refresh_token" in ObservabilityIntegration.__table__.c
    assert "token_expires_at" in ObservabilityIntegration.__table__.c
    for tenant_model in (User, Workspace, WorkspaceMember):
        assert tenant_model.__tablename__ in Base.metadata.tables


@pytest.mark.asyncio
async def test_migration_backfills_legacy_rows_into_default_workspace(
    tmp_path: Path,
) -> None:
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'tenant.db'}")
    try:
        async with engine.begin() as connection:
            await connection.exec_driver_sql(
                "CREATE TABLE projects ("
                "id TEXT PRIMARY KEY, name TEXT, repo_url TEXT, updated_at TEXT)"
            )
            await connection.exec_driver_sql(
                "INSERT INTO projects (id, name, repo_url) VALUES ('p1', 'Legacy', 'acme/legacy')"
            )
            await connection.run_sync(
                lambda sync: upgrade_to_head(sync, f"sqlite:///{tmp_path / 'tenant.db'}")
            )
            await connection.run_sync(
                lambda sync: upgrade_to_head(sync, f"sqlite:///{tmp_path / 'tenant.db'}")
            )

        async with engine.connect() as connection:
            project_row = (
                await connection.exec_driver_sql(
                    "SELECT workspace_id FROM projects WHERE id = 'p1'"
                )
            ).first()
            user_count = (
                await connection.exec_driver_sql("SELECT COUNT(*) FROM users")
            ).scalar_one()
            workspace_slug = (
                await connection.exec_driver_sql("SELECT slug FROM workspaces")
            ).scalar_one()
            member_count = (
                await connection.exec_driver_sql("SELECT COUNT(*) FROM workspace_members")
            ).scalar_one()

        assert project_row is not None
        stored = str(project_row[0]).replace("-", "")
        assert stored == DEFAULT_WORKSPACE_ID.hex
        assert user_count == 1
        assert workspace_slug == DEFAULT_WORKSPACE_SLUG
        assert member_count == 1
        assert SYSTEM_USER_ID is not None
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_github_login_onboarding_workspace_and_project_flow(
    client: httpx.AsyncClient,
    test_app: FastAPI,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = test_app.state.settings
    settings.github_client_id = "client-id"
    settings.github_client_secret = "client-secret"

    login = await client.get("/api/v1/auth/github/login")
    assert login.status_code == 302
    location = urlparse(login.headers["location"])
    query = parse_qs(location.query)
    state = query["state"][0]
    assert query["scope"][0] == "read:user,user:email"
    assert query["client_id"][0] == "client-id"
    redis = test_app.state.redis
    assert await redis.get(f"oauth:login:{state}") == "1"
    assert 0 < await redis.ttl(f"oauth:login:{state}") <= 600

    class FakeAsyncClient:
        def __init__(self, **_: Any) -> None:
            pass

        async def __aenter__(self) -> FakeAsyncClient:
            return self

        async def __aexit__(self, *_: Any) -> None:
            return None

        async def post(self, url: str, **kwargs: Any) -> httpx.Response:
            assert url == "https://github.com/login/oauth/access_token"
            assert kwargs["data"]["redirect_uri"].endswith("/api/v1/auth/github/callback")
            return httpx.Response(200, json={"access_token": "gho_login"})

        async def get(self, url: str, **kwargs: Any) -> httpx.Response:
            if url.endswith("/user/emails"):
                return httpx.Response(
                    200,
                    json=[
                    {"email": "secondary@example.com", "primary": False},
                    {"email": "dev@example.com", "primary": True},
                ],
                )
            assert url == "https://api.github.com/user"
            assert kwargs["headers"]["Authorization"] == "Bearer gho_login"
            return httpx.Response(
                200,
                json={
                    "id": 987654,
                    "login": "octocat",
                    "avatar_url": "https://avatars.example/u/1",
                    "email": None,
                },
            )

    monkeypatch.setattr(
        "app.api.auth.httpx",
        SimpleNamespace(AsyncClient=FakeAsyncClient),
    )

    callback = await client.get(
        "/api/v1/auth/github/callback", params={"code": "abc", "state": state}
    )
    assert callback.status_code == 302
    assert callback.headers["location"].endswith("/onboarding")
    assert "verifix_session" in client.cookies
    set_cookie = callback.headers.get("set-cookie", "")
    assert "HttpOnly" in set_cookie
    assert await redis.get(f"oauth:login:{state}") is None

    async with test_app.state.session_factory() as session:
        user = await session.scalar(select(User).where(User.github_user_id == 987654))
        assert user is not None
        assert user.email == "dev@example.com"
        workspace = await session.scalar(
            select(Workspace)
            .join(WorkspaceMember, WorkspaceMember.workspace_id == Workspace.id)
            .where(WorkspaceMember.user_id == user.id)
        )
        assert workspace is None

    me = await client.get("/api/v1/auth/me")
    assert me.status_code == 200
    assert me.json()["github_username"] == "octocat"
    assert me.json()["active_workspace_id"] is None
    assert me.json()["workspaces"] == []
    assert me.json()["has_projects"] is False

    created_workspace = await client.post(
        "/api/v1/auth/workspaces", json={"name": "Octocat Workspace"}
    )
    assert created_workspace.status_code == 201
    workspace_body = created_workspace.json()
    assert workspace_body["name"] == "Octocat Workspace"
    assert workspace_body["slug"] == "octocat-workspace"
    assert workspace_body["role"] == "owner"
    workspace_id = workspace_body["id"]
    assert "verifix_session" in client.cookies

    me = await client.get("/api/v1/auth/me")
    assert me.status_code == 200
    assert me.json()["active_workspace_id"] == workspace_id
    assert me.json()["workspaces"][0]["id"] == workspace_id
    assert me.json()["workspaces"][0]["role"] == "owner"
    assert me.json()["has_projects"] is False

    # A workspace without any project still needs onboarding.
    logout = await client.post("/api/v1/auth/logout")
    assert logout.status_code == 200
    login = await client.get("/api/v1/auth/github/login")
    state = parse_qs(urlparse(login.headers["location"]).query)["state"][0]
    callback = await client.get(
        "/api/v1/auth/github/callback", params={"code": "abc", "state": state}
    )
    assert callback.status_code == 302
    assert callback.headers["location"].endswith("/onboarding")

    project = await client.post(
        "/api/v1/projects", json={"name": "Octocat project"}
    )
    assert project.status_code == 201
    assert project.json()["repo_url"] is None
    assert project.json()["name"] == "Octocat project"
    assert (await client.get("/api/v1/auth/me")).json()["has_projects"] is True

    logout = await client.post("/api/v1/auth/logout")
    assert logout.status_code == 200
    assert "verifix_session" not in client.cookies

    # A returning user with a project lands on the project overview.
    login = await client.get("/api/v1/auth/github/login")
    state = parse_qs(urlparse(login.headers["location"]).query)["state"][0]
    callback = await client.get(
        "/api/v1/auth/github/callback", params={"code": "abc", "state": state}
    )
    assert callback.status_code == 302
    assert callback.headers["location"].endswith("/projects")


@pytest.mark.asyncio
async def test_auth_guard_rejects_missing_token_and_non_member_workspace(
    client: httpx.AsyncClient,
    test_app: FastAPI,
    session_factory: SessionFactory,
) -> None:
    async with session_factory() as session:
        user = User(github_user_id=555001, github_username="tenant-user")
        session.add(user)
        await session.flush()
        workspace = Workspace(name="Tenant", slug="tenant-a", owner_id=user.id)
        other = Workspace(name="Other", slug="tenant-b", owner_id=user.id)
        session.add_all([workspace, other])
        await session.flush()
        session.add(WorkspaceMember(workspace_id=workspace.id, user_id=user.id))
        await session.commit()
        user_id = user.id
        workspace_id = workspace.id
        other_id = other.id

    assert (await client.get("/api/v1/auth/me")).status_code == 401

    # The signed claim names a workspace the user is not a member of.
    settings = test_app.state.settings
    token = create_session_token(user_id, other_id, settings)
    forbidden = await client.get(
        "/api/v1/projects",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert forbidden.status_code == 403

    # A tampered payload no longer verifies.
    tampered = jwt.encode(
        {
            "sub": str(user_id),
            "workspace_id": str(workspace_id),
            "iat": int(datetime.now(UTC).timestamp()),
            "exp": int((datetime.now(UTC) + timedelta(hours=1)).timestamp()),
        },
        "not-the-signing-key",
        algorithm="HS256",
    )
    assert (
        await client.get(
            "/api/v1/projects",
            headers={"Authorization": f"Bearer {tampered}"},
        )
    ).status_code == 401

    # The claim alone selects the tenant: no X-Workspace-ID header needed.
    token = create_session_token(user_id, workspace_id, settings)
    allowed = await client.get(
        "/api/v1/projects",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert allowed.status_code == 200

    # The header override still works, but only for a member workspace.
    assert (
        await client.get(
            "/api/v1/projects",
            headers={
                "Authorization": f"Bearer {token}",
                "X-Workspace-ID": str(other_id),
            },
        )
    ).status_code == 403


@pytest.mark.asyncio
async def test_workspace_activation_reissues_the_session_cookie(
    client: httpx.AsyncClient,
    test_app: FastAPI,
    session_factory: SessionFactory,
) -> None:
    """Switching the active workspace reissues the cookie with the new claim."""
    workspace_a, user = await _make_workspace(session_factory, "switch-a")
    async with session_factory() as session:
        workspace_b = Workspace(
            name="Switch B", slug="switch-b", owner_id=user.id
        )
        session.add(workspace_b)
        await session.flush()
        session.add(
            WorkspaceMember(workspace_id=workspace_b.id, user_id=user.id, role="member")
        )
        await session.commit()
        workspace_b_id = workspace_b.id

    settings = test_app.state.settings
    token = create_session_token(user.id, workspace_a.id, settings)
    headers = {"Authorization": f"Bearer {token}"}

    me = await client.get("/api/v1/auth/me", headers=headers)
    assert me.status_code == 200
    assert me.json()["active_workspace_id"] == str(workspace_a.id)

    activated = await client.post(
        f"/api/v1/auth/workspaces/{workspace_b_id}/activate", headers=headers
    )
    assert activated.status_code == 200
    assert "verifix_session" in client.cookies

    # The new cookie names the new workspace as the active tenant.
    switched = await client.get("/api/v1/auth/me")
    assert switched.status_code == 200
    assert switched.json()["active_workspace_id"] == str(workspace_b_id)

    # A workspace the user is not a member of cannot be activated.
    denied = await client.post(
        f"/api/v1/auth/workspaces/{uuid4()}/activate", headers=headers
    )
    assert denied.status_code == 403


def test_github_app_jwt_and_private_key_normalization() -> None:
    private_pem = _rsa_private_key()
    settings = Settings(github_app_id="12345", github_private_key=private_pem)
    token = generate_app_jwt(settings)
    decoded = jwt.decode(
        token,
        _rsa_public_key(private_pem),
        algorithms=["RS256"],
        options={"verify_aud": False},
    )
    now = int(datetime.now(UTC).timestamp())
    assert decoded["iss"] == "12345"
    assert now - 120 <= decoded["iat"] <= now - 30
    assert now + 480 <= decoded["exp"] <= now + 560

    escaped = private_pem.strip().replace("\n", "\\n")
    normalized = normalize_private_key(escaped)
    assert normalized.count("BEGIN") == 1
    assert "\n" in normalized
    assert normalize_private_key(normalized).startswith("-----BEGIN")


@pytest.mark.asyncio
async def test_github_installation_token_cache_and_repo_listing() -> None:
    private_pem = _rsa_private_key()
    settings = Settings(github_app_id="12345", github_private_key=private_pem)
    redis = FakeRedis(decode_responses=True)
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url))
        if request.url.path.endswith("/access_tokens"):
            assert request.headers["authorization"].startswith("Bearer ")
            return httpx.Response(201, json={"token": "ghs_install_token"})
        assert request.url.path == "/installation/repositories"
        assert request.headers["authorization"] == "Bearer ghs_install_token"
        return httpx.Response(
            200,
            json={
                "repositories": [
                    {
                        "id": 1,
                        "full_name": "acme/orders",
                        "default_branch": "main",
                        "private": True,
                        "html_url": "https://github.com/acme/orders",
                    }
                ]
            },
        )

    transport = httpx.MockTransport(handler)
    try:
        first = await get_installation_token(
            installation_id=77,
            settings=settings,
            redis_client=redis,
            http_client=httpx.AsyncClient(transport=transport),
        )
        assert first == "ghs_install_token"
        assert await redis.get("gh:inst_token:77") == "ghs_install_token"
        assert 0 < await redis.ttl("gh:inst_token:77") <= 3000

        http = httpx.AsyncClient(transport=transport)
        service = GitHubAppService(settings=settings, redis=redis, http_client=http)
        try:
            assert await service.get_installation_token(77) == "ghs_install_token"
            repos = await service.list_installation_repositories(77)
            assert repos[0]["full_name"] == "acme/orders"
        finally:
            await http.aclose()
    finally:
        await redis.aclose()
    assert seen.count("https://api.github.com/app/installations/77/access_tokens") == 1


@pytest.mark.asyncio
async def test_github_app_connect_flow_and_repository_endpoint(
    client: httpx.AsyncClient,
    test_app: FastAPI,
    session_factory: SessionFactory,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = test_app.state.settings
    settings.github_app_slug = "verifix-test"
    workspace, user = await _make_workspace(session_factory, "github-app")
    headers = _headers(user, workspace, settings)

    install_url = await client.get(
        "/api/v1/integrations/github/install-url",
        headers=headers,
        params={"return_to": "/onboarding?github=connected"},
    )
    assert install_url.status_code == 200
    body = install_url.json()
    assert body["install_url"].startswith(
        "https://github.com/apps/verifix-test/installations/new?"
    )
    state = body["state"]
    stored = json.loads(await test_app.state.redis.get(f"gh:install:{state}"))
    assert stored == {
        "user_id": str(user.id),
        "workspace_id": str(workspace.id),
        "return_to": "/onboarding?github=connected",
    }
    assert 0 < await test_app.state.redis.ttl(f"gh:install:{state}") <= 600

    unsafe = await client.get(
        "/api/v1/integrations/github/install-url",
        headers=headers,
        params={"return_to": "https://evil.example/steal"},
    )
    unsafe_stored = json.loads(
        await test_app.state.redis.get(f"gh:install:{unsafe.json()['state']}")
    )
    assert "return_to" not in unsafe_stored

    async def fake_get_installation(self: GitHubAppService, installation_id: int) -> dict[str, Any]:
        return {"account": {"login": "acme-org", "type": "Organization"}}

    monkeypatch.setattr(GitHubAppService, "get_installation", fake_get_installation)

    callback = await client.get(
        "/api/v1/integrations/github/callback",
        headers=headers,
        params={"installation_id": 4242, "state": state},
    )
    assert callback.status_code == 302
    assert callback.headers["location"].endswith("/onboarding?github=connected")

    async with session_factory() as session:
        integration = await session.scalar(
            select(VcsIntegration).where(VcsIntegration.installation_id == 4242)
        )
        assert integration is not None
        assert integration.workspace_id == workspace.id
        assert integration.auth_mode == "github_app"
        assert integration.account_login == "acme-org"
        integration_id = str(integration.id)

    async def fake_list(self: GitHubAppService, installation_id: int) -> list[dict[str, Any]]:
        assert installation_id == 4242
        return [{"id": 9, "full_name": "acme-org/orders"}]

    monkeypatch.setattr(GitHubAppService, "list_installation_repositories", fake_list)
    repos = await client.get(
        f"/api/v1/integrations/github/{integration_id}/repositories",
        headers=headers,
    )
    assert repos.status_code == 200
    assert repos.json()[0]["full_name"] == "acme-org/orders"


@pytest.mark.asyncio
async def test_github_install_state_is_bound_to_the_issuing_user(
    client: httpx.AsyncClient,
    test_app: FastAPI,
    session_factory: SessionFactory,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Another signed-in user cannot complete someone else's install state."""
    settings = test_app.state.settings
    settings.github_app_slug = "verifix-test"
    workspace, user = await _make_workspace(session_factory, "install-owner")
    other_workspace, other_user = await _make_workspace(session_factory, "install-other")

    install_url = await client.get(
        "/api/v1/integrations/github/install-url",
        headers=_headers(user, workspace, settings),
    )
    state = install_url.json()["state"]

    async def fake_get_installation(
        self: GitHubAppService, installation_id: int
    ) -> dict[str, Any]:
        return {"account": {"login": "acme-org", "type": "Organization"}}

    monkeypatch.setattr(GitHubAppService, "get_installation", fake_get_installation)

    denied = await client.get(
        "/api/v1/integrations/github/callback",
        headers=_headers(other_user, other_workspace, settings),
        params={"installation_id": 5150, "state": state},
    )
    assert denied.status_code == 403


@pytest.mark.asyncio
async def test_sentry_connect_flow_and_project_listing(
    client: httpx.AsyncClient,
    test_app: FastAPI,
    session_factory: SessionFactory,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = test_app.state.settings
    settings.sentry_app_slug = "verifix-sentry"
    workspace, user = await _make_workspace(session_factory, "sentry-app")
    headers = _headers(user, workspace, settings)

    install = await client.get(
        "/api/v1/integrations/sentry/install-url",
        headers=headers,
        params={"return_to": "/onboarding?sentry=connected"},
    )
    assert install.status_code == 200
    install_body = install.json()
    state = install_body["state"]
    assert install_body["install_url"] == (
        "https://sentry.io/sentry-apps/verifix-sentry"
        f"/external-install/?state={state}"
    )
    stored = json.loads(await test_app.state.redis.get(f"sentry:install:{state}"))
    assert stored == {
        "user_id": str(user.id),
        "workspace_id": str(workspace.id),
        "return_to": "/onboarding?sentry=connected",
    }
    assert 0 < await test_app.state.redis.ttl(f"sentry:install:{state}") <= 600

    async def fake_exchange(
        self: SentryAppService, installation_uuid: str, code: str
    ) -> dict[str, Any]:
        assert installation_uuid == "install-uuid-1"
        assert code == "sentry-code"
        return {
            "token": "sentry-access-token-1234",
            "refreshToken": "sentry-refresh-token-5678",
            "expiresAt": (datetime.now(UTC) + timedelta(hours=1)).isoformat(),
        }

    monkeypatch.setattr(SentryAppService, "exchange_authorization_code", fake_exchange)
    unauthenticated = await client.get(
        "/api/v1/integrations/sentry/callback",
        params={
            "code": "sentry-code",
            "installationId": "install-uuid-1",
            "orgSlug": "acme-sentry",
        },
    )
    assert unauthenticated.status_code == 401

    # The callback completes from the state even without the session cookie,
    # e.g. when the browser returns from Sentry across sites.
    callback = await client.get(
        "/api/v1/integrations/sentry/callback",
        params={
            "code": "sentry-code",
            "installationId": "install-uuid-1",
            "orgSlug": "acme-sentry",
            "state": state,
        },
    )
    assert callback.status_code == 302
    assert callback.headers["location"].endswith("/onboarding?sentry=connected")
    assert await test_app.state.redis.get(f"sentry:install:{state}") is None

    async with session_factory() as session:
        integration = await session.scalar(
            select(ObservabilityIntegration).where(
                ObservabilityIntegration.installation_uuid == "install-uuid-1"
            )
        )
        assert integration is not None
        assert integration.workspace_id == workspace.id
        assert integration.auth_mode == "sentry_app"
        assert integration.org_slug == "acme-sentry"
        assert decrypt_secret(integration.encrypted_api_token or "") == "sentry-access-token-1234"
        assert (
            decrypt_secret(integration.encrypted_refresh_token or "")
            == "sentry-refresh-token-5678"
        )
        assert integration.token_expires_at is not None
        integration_id = str(integration.id)

    async def fake_projects(
        self: SentryAppService,
        db: AsyncSession,
        integration: ObservabilityIntegration,
    ) -> list[dict[str, Any]]:
        return [{"id": "1", "slug": "orders", "name": "Orders", "platform": "python"}]

    monkeypatch.setattr(SentryAppService, "list_organization_projects", fake_projects)
    projects = await client.get(
        f"/api/v1/integrations/sentry/{integration_id}/projects", headers=headers
    )
    assert projects.status_code == 200
    assert projects.json()[0]["slug"] == "orders"

    other_workspace, other_user = await _make_workspace(session_factory, "sentry-other")
    other_headers = _headers(other_user, other_workspace, settings)
    denied = await client.get(
        f"/api/v1/integrations/sentry/{integration_id}/projects", headers=other_headers
    )
    assert denied.status_code == 404


@pytest.mark.asyncio
async def test_sentry_callback_defaults_to_onboarding_without_a_project(
    client: httpx.AsyncClient,
    test_app: FastAPI,
    session_factory: SessionFactory,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = test_app.state.settings
    settings.sentry_app_slug = "verifix-sentry"
    workspace, user = await _make_workspace(session_factory, "sentry-onboard-default")
    headers = _headers(user, workspace, settings)

    async def fake_exchange(
        self: SentryAppService, installation_uuid: str, code: str
    ) -> dict[str, Any]:
        return {
            "token": f"token-{installation_uuid}",
            "refreshToken": f"refresh-{installation_uuid}",
            "expiresAt": (datetime.now(UTC) + timedelta(hours=1)).isoformat(),
        }

    monkeypatch.setattr(SentryAppService, "exchange_authorization_code", fake_exchange)

    first_install = await client.get(
        "/api/v1/integrations/sentry/install-url", headers=headers
    )
    first_state = first_install.json()["state"]
    first_callback = await client.get(
        "/api/v1/integrations/sentry/callback",
        params={
            "code": "code-1",
            "installationId": "install-onboard-1",
            "orgSlug": "acme",
            "state": first_state,
        },
    )
    assert first_callback.status_code == 302
    assert first_callback.headers["location"].endswith("/onboarding?sentry=connected")

    async with session_factory() as session:
        session.add(
            Project(
                workspace_id=workspace.id,
                name="orders-api",
                repo_url="acme/orders",
            )
        )
        await session.commit()

    second_install = await client.get(
        "/api/v1/integrations/sentry/install-url", headers=headers
    )
    second_state = second_install.json()["state"]
    second_callback = await client.get(
        "/api/v1/integrations/sentry/callback",
        params={
            "code": "code-2",
            "installationId": "install-onboard-2",
            "orgSlug": "acme",
            "state": second_state,
        },
    )
    assert second_callback.status_code == 302
    assert second_callback.headers["location"].endswith(
        "/manage?tab=integrations&sentry=connected"
    )


@pytest.mark.asyncio
async def test_sentry_token_refresh_persists_encrypted_pair(
    session_factory: SessionFactory,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    workspace, _ = await _make_workspace(session_factory, "sentry-refresh")
    async with session_factory() as session:
        integration = ObservabilityIntegration(
            workspace_id=workspace.id,
            name="Sentry refresh",
            provider="sentry",
            auth_mode="sentry_app",
            installation_uuid="refresh-uuid",
            org_slug="acme",
            encrypted_api_token=encrypt_secret("old-access-token-0000"),
            encrypted_refresh_token=encrypt_secret("old-refresh-token-0000"),
            token_expires_at=datetime.now(UTC) - timedelta(minutes=10),
        )
        session.add(integration)
        await session.commit()
        integration_id = integration.id

        calls: list[str] = []

        async def fake_refresh(
            self: SentryAppService, installation_uuid: str, refresh_token: str
        ) -> dict[str, Any]:
            calls.append(refresh_token)
            return {
                "access_token": "new-access-token-1111",
                "refresh_token": "new-refresh-token-2222",
                "expires_at": (datetime.now(UTC) + timedelta(hours=2)).isoformat(),
            }

        monkeypatch.setattr(SentryAppService, "refresh_access_token", fake_refresh)
        token = await get_valid_sentry_token(session, integration)
        assert token == "new-access-token-1111"
        assert calls == ["old-refresh-token-0000"]

        await session.refresh(integration)
        assert decrypt_secret(integration.encrypted_api_token or "") == "new-access-token-1111"
        assert (
            decrypt_secret(integration.encrypted_refresh_token or "")
            == "new-refresh-token-2222"
        )
        assert integration.token_hint == "new-••••1111"
        assert integration.token_expires_at is not None
        expires_at = integration.token_expires_at
        if expires_at.tzinfo is None:
            expires_at = expires_at.replace(tzinfo=UTC)
        assert expires_at > datetime.now(UTC) + timedelta(minutes=30)

        # Fresh token is reused without refreshing again.
        assert await SentryAppService.get_valid_sentry_token(session, integration) == (
            "new-access-token-1111"
        )
        assert calls == ["old-refresh-token-0000"]
        assert integration_id is not None


@pytest.mark.asyncio
async def test_sentry_token_provider_mints_fresh_token_for_workspace(
    session_factory: SessionFactory,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    workspace, _ = await _make_workspace(session_factory, "sentry-provider")
    async with session_factory() as session:
        session.add(
            ObservabilityIntegration(
                workspace_id=workspace.id,
                name="Sentry provider",
                provider="sentry",
                auth_mode="sentry_app",
                installation_uuid="provider-uuid",
                org_slug="acme",
                encrypted_api_token=encrypt_secret("expired-access-token-0000"),
                encrypted_refresh_token=encrypt_secret("refresh-token-0000"),
                token_expires_at=datetime.now(UTC) - timedelta(minutes=10),
            )
        )
        await session.commit()

    refreshed: list[str] = []

    async def fake_refresh(
        self: SentryAppService, installation_uuid: str, refresh_token: str
    ) -> dict[str, Any]:
        refreshed.append(installation_uuid)
        return {
            "access_token": "fresh-access-token-3333",
            "refresh_token": "fresh-refresh-token-4444",
            "expires_at": (datetime.now(UTC) + timedelta(hours=2)).isoformat(),
        }

    monkeypatch.setattr(SentryAppService, "refresh_access_token", fake_refresh)
    provider = sentry_token_provider(
        session_factory, workspace.id, installation_uuid="provider-uuid"
    )

    assert await provider() == "fresh-access-token-3333"
    assert refreshed == ["provider-uuid"]

    # A second request reuses the freshly stored token without refreshing again.
    assert await provider() == "fresh-access-token-3333"
    assert refreshed == ["provider-uuid"]


@pytest.mark.asyncio
async def test_sentry_token_provider_returns_none_without_integration(
    session_factory: SessionFactory,
) -> None:
    workspace, _ = await _make_workspace(session_factory, "sentry-no-provider")
    provider = sentry_token_provider(session_factory, workspace.id)

    assert await provider() is None


@pytest.mark.asyncio
async def test_sentry_public_webhook_routes_to_installation_workspace(
    client: httpx.AsyncClient,
    test_app: FastAPI,
    session_factory: SessionFactory,
) -> None:
    settings = test_app.state.settings
    settings.sentry_client_secret = "sentry-webhook-client-secret"
    workspace_a, _ = await _make_workspace(session_factory, "hook-a")
    workspace_b, _ = await _make_workspace(session_factory, "hook-b")

    async with session_factory() as session:
        integration_a = ObservabilityIntegration(
            workspace_id=workspace_a.id,
            name="Sentry A",
            provider="sentry",
            auth_mode="sentry_app",
            installation_uuid="hook-install-a",
            org_slug="acme-a",
            encrypted_api_token=encrypt_secret("token-a-1234"),
            token_expires_at=datetime.now(UTC) + timedelta(hours=1),
        )
        integration_b = ObservabilityIntegration(
            workspace_id=workspace_b.id,
            name="Sentry B",
            provider="sentry",
            auth_mode="sentry_app",
            installation_uuid="hook-install-b",
            org_slug="acme-b",
            encrypted_api_token=encrypt_secret("token-b-1234"),
            token_expires_at=datetime.now(UTC) + timedelta(hours=1),
        )
        session.add_all([integration_a, integration_b])
        await session.flush()
        project_a = Project(
            workspace_id=workspace_a.id,
            name="Orders A",
            repo_url="acme-a/orders",
            service_name="orders-a",
            observability_project_slug="orders-project-a",
            observability_integration_id=integration_a.id,
        )
        session.add(project_a)
        await session.commit()

    payload = make_sentry_payload()
    payload["installation"] = {"uuid": "hook-install-a"}
    payload["data"]["issue"] = {"project": {"slug": "orders-project-a"}}
    raw = json.dumps(payload, separators=(",", ":")).encode()
    signature = hmac.new(b"sentry-webhook-client-secret", raw, hashlib.sha256).hexdigest()

    response = await client.post(
        "/api/v1/webhooks/sentry",
        content=raw,
        headers={
            "content-type": "application/json",
            "Sentry-Hook-Signature": signature,
        },
    )
    assert response.status_code == 202
    incident_id = response.json()["incident_id"]
    async with session_factory() as session:
        incident = await session.get(Incident, incident_id)
        assert incident is not None
        assert incident.workspace_id == workspace_a.id

    wrong_payload = dict(payload)
    wrong_payload["data"] = {
        **payload["data"],
        "issue": {"project": {"slug": "unknown-project"}},
    }
    wrong_raw = json.dumps(wrong_payload, separators=(",", ":")).encode()
    wrong_sig = hmac.new(b"sentry-webhook-client-secret", wrong_raw, hashlib.sha256).hexdigest()
    wrong = await client.post(
        "/api/v1/webhooks/sentry",
        content=wrong_raw,
        headers={
            "content-type": "application/json",
            "Sentry-Hook-Signature": wrong_sig,
        },
    )
    assert wrong.status_code == 404

    bad_sig = await client.post(
        "/api/v1/webhooks/sentry",
        content=raw,
        headers={
            "content-type": "application/json",
            "Sentry-Hook-Signature": "deadbeef",
        },
    )
    assert bad_sig.status_code == 401


@pytest.mark.asyncio
async def test_sentry_event_alert_webhook_routes_by_project_url(
    client: httpx.AsyncClient,
    test_app: FastAPI,
    session_factory: SessionFactory,
) -> None:
    """Event alert payloads carry the project slug only in the resource URL."""
    settings = test_app.state.settings
    settings.sentry_client_secret = "sentry-webhook-client-secret"
    workspace, _ = await _make_workspace(session_factory, "url-hook")

    async with session_factory() as session:
        integration = ObservabilityIntegration(
            workspace_id=workspace.id,
            name="Sentry",
            provider="sentry",
            auth_mode="sentry_app",
            installation_uuid="url-install",
            org_slug="acme",
            encrypted_api_token=encrypt_secret("token-1234"),
            token_expires_at=datetime.now(UTC) + timedelta(hours=1),
        )
        session.add(integration)
        await session.flush()
        session.add(
            Project(
                workspace_id=workspace.id,
                name="Orders",
                repo_url="acme/orders",
                service_name="orders-api",
                observability_project_slug="orders-project",
                observability_integration_id=integration.id,
            )
        )
        await session.commit()

    payload = make_sentry_payload()
    payload["action"] = "triggered"
    payload["installation"] = {"uuid": "url-install"}
    payload["data"]["event"]["url"] = (
        "https://sentry.io/api/0/projects/acme/orders-project/events/" + "a" * 32 + "/"
    )
    raw = json.dumps(payload, separators=(",", ":")).encode()
    signature = hmac.new(b"sentry-webhook-client-secret", raw, hashlib.sha256).hexdigest()

    response = await client.post(
        "/api/v1/webhooks/sentry",
        content=raw,
        headers={
            "content-type": "application/json",
            "Sentry-Hook-Signature": signature,
            "Sentry-Hook-Resource": "event_alert",
        },
    )
    assert response.status_code == 202
    async with session_factory() as session:
        incident = await session.get(Incident, response.json()["incident_id"])
        assert incident is not None
        assert incident.workspace_id == workspace.id
        assert incident.service_name == "orders-api"


@pytest.mark.asyncio
async def test_sentry_public_issue_webhook_stores_snapshot_without_api_call(
    client: httpx.AsyncClient,
    test_app: FastAPI,
    session_factory: SessionFactory,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = test_app.state.settings
    settings.sentry_client_secret = "sentry-webhook-client-secret"
    workspace, _ = await _make_workspace(session_factory, "issue-hook")

    async with session_factory() as session:
        integration = ObservabilityIntegration(
            workspace_id=workspace.id,
            name="Sentry",
            provider="sentry",
            api_url="https://sentry.io/api/0",
            auth_mode="sentry_app",
            installation_uuid="issue-install",
            org_slug="acme",
            encrypted_api_token=encrypt_secret("token-1234"),
            token_expires_at=datetime.now(UTC) + timedelta(hours=1),
        )
        session.add(integration)
        await session.flush()
        session.add(
            Project(
                workspace_id=workspace.id,
                name="Orders",
                repo_url="acme/orders",
                service_name="orders-api",
                observability_project_slug="orders-project",
                observability_integration_id=integration.id,
            )
        )
        await session.commit()

    fetched: list[str] = []

    async def _fake_fetch(
        db: AsyncSession,
        integration: ObservabilityIntegration,
        issue_id: str,
        **kwargs: object,
    ) -> dict[str, Any]:
        fetched.append(issue_id)
        raise AssertionError("the webhook handler must not call the Sentry API")

    monkeypatch.setattr(
        "app.integrations.sentry_app.fetch_issue_latest_event",
        _fake_fetch,
        raising=False,
    )

    payload = {
        "action": "created",
        "installation": {"uuid": "issue-install"},
        "data": {
            "issue": {
                "id": "123456",
                "title": "TypeError",
                "project": {"slug": "orders-project"},
                "metadata": {"type": "TypeError", "value": "not subscriptable"},
            }
        },
    }
    raw = json.dumps(payload, separators=(",", ":")).encode()
    signature = hmac.new(b"sentry-webhook-client-secret", raw, hashlib.sha256).hexdigest()
    response = await client.post(
        "/api/v1/webhooks/sentry",
        content=raw,
        headers={
            "content-type": "application/json",
            "Sentry-Hook-Signature": signature,
            "Sentry-Hook-Resource": "issue",
        },
    )
    assert response.status_code == 202
    assert fetched == []

    async with session_factory() as session:
        incident = await session.get(Incident, response.json()["incident_id"])
        assert incident is not None
        assert incident.workspace_id == workspace.id
        assert incident.exception_type == "TypeError"
        assert incident.service_name == "orders-api"
        # An issue webhook carries no tags, so the environment stays unknown and
        # the snapshot is marked for asynchronous enrichment.
        assert incident.environment == "unknown"
        snapshot = incident.scrubbed_payload.get("sentry_snapshot")
        assert isinstance(snapshot, dict)
        assert snapshot["issue_id"] == "123456"
        assert snapshot["org_slug"] == "acme"
        assert snapshot["resource"] == "issue"
        assert snapshot["enrichment_required"] is True
        assert snapshot["frames"] == []


@pytest.mark.asyncio
async def test_sentry_event_alert_webhook_stores_stacktrace_snapshot(
    client: httpx.AsyncClient,
    test_app: FastAPI,
    session_factory: SessionFactory,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = test_app.state.settings
    settings.sentry_client_secret = "sentry-webhook-client-secret"
    workspace, _ = await _make_workspace(session_factory, "event-hook")

    async with session_factory() as session:
        integration = ObservabilityIntegration(
            workspace_id=workspace.id,
            name="Sentry",
            provider="sentry",
            api_url="https://sentry.io/api/0",
            auth_mode="sentry_app",
            installation_uuid="event-install",
            org_slug="acme",
            encrypted_api_token=encrypt_secret("token-1234"),
            token_expires_at=datetime.now(UTC) + timedelta(hours=1),
        )
        session.add(integration)
        await session.flush()
        session.add(
            Project(
                workspace_id=workspace.id,
                name="Orders",
                repo_url="acme/orders",
                service_name="orders-api",
                observability_project_slug="orders-project",
                observability_integration_id=integration.id,
            )
        )
        await session.commit()

    async def _fail_fetch(*args: object, **kwargs: object) -> dict[str, Any]:
        raise AssertionError("the webhook handler must not call the Sentry API")

    monkeypatch.setattr(
        "app.integrations.sentry_app.fetch_issue_latest_event",
        _fail_fetch,
        raising=False,
    )

    payload = {
        "action": "created",
        "installation": {"uuid": "event-install"},
        "data": {
            "issue": {
                "id": "123456",
                "title": "TypeError",
                "project": {"slug": "orders-project"},
            },
            "event": {
                "event_id": "b" * 32,
                "issue_id": "123456",
                "title": "TypeError",
                "culprit": "app/orders.py in create_order",
                "release": "orders-api@1.4.2",
                "tags": {"environment": "production"},
                "exception": {
                    "values": [
                        {
                            "type": "TypeError",
                            "value": "'NoneType' object is not subscriptable",
                            "stacktrace": {
                                "frames": [
                                    {
                                        "filename": "app/orders.py",
                                        "function": "create_order",
                                        "lineno": 42,
                                        "in_app": True,
                                        "context_line": "promo = request.promo['code']",
                                    }
                                ]
                            },
                        }
                    ]
                },
            }
        },
    }
    raw = json.dumps(payload, separators=(",", ":")).encode()
    signature = hmac.new(b"sentry-webhook-client-secret", raw, hashlib.sha256).hexdigest()
    response = await client.post(
        "/api/v1/webhooks/sentry",
        content=raw,
        headers={
            "content-type": "application/json",
            "Sentry-Hook-Signature": signature,
            "Sentry-Hook-Resource": "event_alert",
        },
    )
    assert response.status_code == 202

    async with session_factory() as session:
        incident = await session.get(Incident, response.json()["incident_id"])
        assert incident is not None
        snapshot = incident.scrubbed_payload.get("sentry_snapshot")
        assert isinstance(snapshot, dict)
        assert snapshot["resource"] == "event_alert"
        assert snapshot["org_slug"] == "acme"
        assert snapshot["issue_id"] == "123456"
        assert snapshot["event_id"] == "b" * 32
        assert snapshot["region"] == "sentry.io"
        assert snapshot["api_base"] == "https://sentry.io"
        assert snapshot["frames"][0]["filename"] == "app/orders.py"
        assert snapshot["frames"][0]["lineno"] == 42
        assert snapshot["enrichment_required"] is False


@pytest.mark.asyncio
async def test_sentry_public_non_error_webhooks_are_ignored(
    client: httpx.AsyncClient,
    test_app: FastAPI,
    session_factory: SessionFactory,
) -> None:
    settings = test_app.state.settings
    settings.sentry_client_secret = "sentry-webhook-client-secret"
    workspace, _ = await _make_workspace(session_factory, "ignore-hook")

    async with session_factory() as session:
        integration = ObservabilityIntegration(
            workspace_id=workspace.id,
            name="Sentry",
            provider="sentry",
            auth_mode="sentry_app",
            installation_uuid="ignore-install",
            org_slug="acme",
            encrypted_api_token=encrypt_secret("token-1234"),
            token_expires_at=datetime.now(UTC) + timedelta(hours=1),
        )
        session.add(integration)
        await session.flush()
        session.add(
            Project(
                workspace_id=workspace.id,
                name="Orders",
                repo_url="acme/orders",
                service_name="orders-api",
                observability_project_slug="orders-project",
                observability_integration_id=integration.id,
            )
        )
        await session.commit()

    cases = [
        {
            "action": "resolved",
            "installation": {"uuid": "ignore-install"},
            "data": {"issue": {"id": "1", "project": {"slug": "orders-project"}}},
        },
        {
            "action": "created",
            "installation": {"uuid": "ignore-install"},
            "data": {"installation": {"uuid": "ignore-install"}},
        },
    ]
    for payload in cases:
        raw = json.dumps(payload, separators=(",", ":")).encode()
        signature = hmac.new(
            b"sentry-webhook-client-secret", raw, hashlib.sha256
        ).hexdigest()
        response = await client.post(
            "/api/v1/webhooks/sentry",
            content=raw,
            headers={
                "content-type": "application/json",
                "Sentry-Hook-Signature": signature,
            },
        )
        assert response.status_code == 200
        assert response.json() == {"status": "ignored"}

    async with session_factory() as session:
        incidents = (await session.execute(select(Incident))).scalars().all()
        assert incidents == []


@pytest.mark.asyncio
async def test_manual_crud_keeps_manual_auth_modes(
    client: httpx.AsyncClient,
    test_app: FastAPI,
) -> None:
    vcs = await client.post(
        "/api/v1/integrations/vcs",
        json={"name": "Manual GitHub", "provider": "github", "token": "ghp_manual_token_1234"},
    )
    assert vcs.status_code == 201
    assert vcs.json()["auth_mode"] == "manual_pat"

    obs = await client.post(
        "/api/v1/integrations/observability",
        json={
            "name": "Manual Sentry",
            "provider": "sentry",
            "api_token": "sentry_manual_token_1234",
        },
    )
    assert obs.status_code == 201
    assert obs.json()["auth_mode"] == "manual_token"


@pytest.mark.asyncio
async def test_sandbox_global_presets_are_readable_but_not_mutable(
    client: httpx.AsyncClient,
    test_app: FastAPI,
    session_factory: SessionFactory,
) -> None:
    settings = test_app.state.settings
    workspace, user = await _make_workspace(session_factory, "sandbox-scope")
    headers = _headers(user, workspace, settings)
    async with session_factory() as session:
        global_profile = SandboxProfile(
            workspace_id=None,
            name="Global Python",
            ecosystem="python",
            base_image="python:3.12-slim",
            package_manager="pip",
            generation_mode="manual",
            default_test_command="pytest",
            manifest_hash="abc123",
        )
        session.add(global_profile)
        await session.commit()
        profile_id = global_profile.id

    listed = await client.get("/api/v1/sandboxes", headers=headers)
    assert listed.status_code == 200
    assert any(item["id"] == str(profile_id) for item in listed.json())

    updated = await client.put(
        f"/api/v1/sandboxes/{profile_id}",
        headers=headers,
        json={"name": "Hijacked"},
    )
    assert updated.status_code == 404
    deleted = await client.delete(f"/api/v1/sandboxes/{profile_id}", headers=headers)
    assert deleted.status_code == 404


@pytest.mark.asyncio
async def test_github_app_vcs_connection_test_mints_installation_token(
    client: httpx.AsyncClient,
    test_app: FastAPI,
    session_factory: SessionFactory,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = test_app.state.settings
    workspace, user = await _make_workspace(session_factory, "vcs-test")
    async with session_factory() as session:
        integration = VcsIntegration(
            workspace_id=workspace.id,
            name="GitHub App (acme-org)",
            provider="github",
            api_url="https://api.github.com",
            auth_mode="github_app",
            installation_id=4242,
        )
        session.add(integration)
        await session.commit()
        await session.refresh(integration)
        integration_id = str(integration.id)

    async def fake_get_installation_token(
        self: GitHubAppService, installation_id: int
    ) -> str:
        assert installation_id == 4242
        return "ghs_install_token"

    monkeypatch.setattr(
        GitHubAppService, "get_installation_token", fake_get_installation_token
    )
    calls: list[tuple[str, str]] = []

    async def fake_probe(
        method: str,
        url: str,
        *,
        headers: dict[str, str] | None = None,
        json_body: dict[str, str] | None = None,
    ) -> tuple[bool, int | None, str]:
        calls.append((url, (headers or {}).get("Authorization", "")))
        return True, 200, "Connection successful"

    monkeypatch.setattr("app.api.integrations._probe", fake_probe)
    headers = _headers(user, workspace, settings)

    tested = await client.post(
        f"/api/v1/integrations/vcs/{integration_id}/test", headers=headers
    )
    assert tested.status_code == 200
    assert tested.json()["ok"] is True
    assert tested.json()["last_test_status"] == "ok"
    assert calls[0] == (
        "https://api.github.com/installation/repositories",
        "Bearer ghs_install_token",
    )

    with_repo = await client.post(
        f"/api/v1/integrations/vcs/{integration_id}/test",
        headers=headers,
        params={"repo_url": "acme-org/orders"},
    )
    assert with_repo.status_code == 200
    assert calls[1] == (
        "https://api.github.com/repos/acme-org/orders",
        "Bearer ghs_install_token",
    )


def test_router_paths_registered(test_app: FastAPI) -> None:
    paths = test_app.openapi()["paths"]
    assert "/api/v1/auth/github/login" in paths
    assert "/api/v1/auth/github/callback" in paths
    assert "/api/v1/auth/me" in paths
    assert "/api/v1/auth/logout" in paths
    assert "/api/v1/integrations/github/install-url" in paths
    assert "/api/v1/integrations/github/callback" in paths
    assert "/api/v1/integrations/sentry/install-url" in paths
    assert "/api/v1/integrations/sentry/callback" in paths
    assert "/api/v1/webhooks/sentry" in paths
    assert uuid4() != DEFAULT_WORKSPACE_ID
