"""Demo Workspace, dry-run PR policy, and demo queue coverage."""

from __future__ import annotations

from types import SimpleNamespace
from uuid import UUID, uuid4

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import select

from app.api.workspaces import DEMO_BASE_COMMIT, DEMO_FINGERPRINT
from app.config import Settings
from app.core.auth import create_session_token
from app.db import SessionFactory
from app.models import (
    Incident,
    Project,
    RemediationRun,
    User,
    Workspace,
    WorkspaceMember,
)

DEMO_URL = "/api/v1/workspaces/demo"


async def _sign_in(factory: SessionFactory) -> tuple[SimpleNamespace, dict[str, str], Settings]:
    """A signed-in user with no workspace, plus the bearer headers for them."""
    settings = Settings(jwt_secret_key="demo-tests-secret", run_migrations_on_startup=False)
    async with factory() as session:
        user = User(
            github_user_id=abs(hash(uuid4().hex)) % 1_000_000 + 40_000,
            github_username="demo-tester",
        )
        session.add(user)
        await session.commit()
        user_id = user.id
    token = create_session_token(user_id, None, settings)
    return (
        SimpleNamespace(id=user_id),
        {"Authorization": f"Bearer {token}"},
        settings,
    )


@pytest.fixture
def settings_override(test_app: FastAPI) -> Settings:
    settings: Settings = test_app.state.settings
    settings.jwt_secret_key = "demo-tests-secret"
    return settings


@pytest.mark.asyncio
async def test_demo_workspace_is_seeded_once_and_activated(
    client: httpx.AsyncClient,
    test_app: FastAPI,
    session_factory: SessionFactory,
    settings_override: Settings,
) -> None:
    user, headers, _ = await _sign_in(session_factory)

    first = await client.post(DEMO_URL, headers=headers)
    assert first.status_code == 201, first.text
    body = first.json()
    assert body["is_demo"] is True
    assert body["redirect_to"] == f"/projects/{body['project_id']}"
    workspace_id = UUID(body["workspace_id"])
    project_id = UUID(body["project_id"])

    # The session now points at the demo workspace.
    me = await client.get("/api/v1/auth/me", headers=headers)
    assert me.status_code == 200
    assert me.json()["active_workspace_id"] == str(workspace_id)
    assert me.json()["has_workspace"] is True
    assert me.json()["active_workspace"]["is_demo"] is True

    async with session_factory() as session:
        workspace = await session.get(Workspace, workspace_id)
        project = await session.get(Project, project_id)
        member = await session.scalar(
            select(WorkspaceMember).where(
                WorkspaceMember.workspace_id == workspace_id,
                WorkspaceMember.user_id == user.id,
            )
        )
        incident = await session.scalar(
            select(Incident).where(Incident.workspace_id == workspace_id)
        )
        runs = (
            (
                await session.execute(
                    select(RemediationRun).where(RemediationRun.workspace_id == workspace_id)
                )
            )
            .scalars()
            .all()
        )

    assert workspace is not None and workspace.is_demo is True
    assert member is not None and member.role == "owner"
    assert project is not None and project.is_demo is True
    assert incident is not None
    assert incident.status == "awaiting_approval"
    assert incident.top_frames
    assert len(runs) == 1
    run = runs[0]
    assert run.status == "awaiting_approval"
    assert run.pr_mode == "simulated"
    assert run.pr_url is None
    assert run.branch_name == "fix/demo-promo000"
    assert run.pr_title
    assert run.pr_body
    assert run.is_draft is False
    assert run.confidence_score > 0.8

    # Idempotent: a repeat call reuses the workspace and project.
    second = await client.post(DEMO_URL, headers=headers)
    assert second.status_code == 201
    assert second.json()["workspace_id"] == str(workspace_id)
    assert second.json()["project_id"] == str(project_id)

    async with session_factory() as session:
        demo_workspaces = (
            (
                await session.execute(
                    select(Workspace)
                    .join(WorkspaceMember, WorkspaceMember.workspace_id == Workspace.id)
                    .where(
                        WorkspaceMember.user_id == user.id,
                        Workspace.is_demo.is_(True),
                    )
                )
            )
            .scalars()
            .all()
        )
        project_count = len(
            (await session.execute(select(Project).where(Project.workspace_id == workspace_id)))
            .scalars()
            .all()
        )
    assert len(demo_workspaces) == 1
    assert project_count == 1


@pytest.mark.asyncio
async def test_demo_workspace_is_seeded_for_each_user(
    client: httpx.AsyncClient,
    session_factory: SessionFactory,
    settings_override: Settings,
) -> None:
    """Every user gets their own demo workspace, project, incident and run."""
    first_user, first_headers, _ = await _sign_in(session_factory)
    second_user, second_headers, _ = await _sign_in(session_factory)

    first = await client.post(DEMO_URL, headers=first_headers)
    client.cookies.clear()
    second = await client.post(DEMO_URL, headers=second_headers)
    assert first.status_code == 201, first.text
    assert second.status_code == 201, second.text
    assert first.json()["workspace_id"] != second.json()["workspace_id"]
    assert first.json()["project_id"] != second.json()["project_id"]

    async with session_factory() as session:
        incidents = (await session.execute(select(Incident))).scalars().all()
    assert len(incidents) == 2
    assert {incident.workspace_id for incident in incidents} == {
        UUID(first.json()["workspace_id"]),
        UUID(second.json()["workspace_id"]),
    }


@pytest.mark.asyncio
async def test_demo_workspace_requires_authentication(client: httpx.AsyncClient) -> None:
    assert (await client.post(DEMO_URL)).status_code in {401, 403}


@pytest.mark.asyncio
async def test_demo_workspace_blocks_external_configuration(
    client: httpx.AsyncClient,
    session_factory: SessionFactory,
    settings_override: Settings,
) -> None:
    _, headers, _ = await _sign_in(session_factory)
    settings_override.enable_notification_integrations = True
    created = await client.post(DEMO_URL, headers=headers)
    workspace_id = created.json()["workspace_id"]

    blocked = [
        (
            "POST",
            "/api/v1/integrations/vcs",
            {
                "name": "pat",
                "provider": "github",
                "api_url": "https://api.github.com",
                "token": "ghp_x",
            },
        ),
        (
            "POST",
            "/api/v1/integrations/llm",
            {"name": "llm", "provider": "openai", "api_key": "sk-x"},
        ),
        (
            "POST",
            "/api/v1/integrations/notifications",
            {"name": "slack", "provider": "slack", "webhook_url": "https://hooks.example/x"},
        ),
        ("POST", "/api/v1/projects", {"name": "real-project", "repo_url": "acme/widgets"}),
        ("PUT", f"/api/v1/projects/{uuid4()}", {"name": "changed"}),
        ("DELETE", f"/api/v1/projects/{uuid4()}", None),
        (
            "POST",
            "/api/v1/sandboxes",
            {
                "name": "demo-profile",
                "ecosystem": "python",
                "base_image": "python:3.12-slim",
                "default_test_command": "python -m pytest -q",
            },
        ),
        ("PUT", f"/api/v1/sandboxes/{uuid4()}", {"name": "changed"}),
        ("DELETE", f"/api/v1/sandboxes/{uuid4()}", None),
        ("POST", f"/api/v1/sandboxes/{uuid4()}/build", None),
        ("GET", "/api/v1/integrations/github/install-url", None),
        ("GET", "/api/v1/integrations/sentry/install-url", None),
    ]
    for method, path, payload in blocked:
        response = await client.request(method, path, headers=headers, json=payload)
        assert response.status_code == 403, f"{method} {path}: {response.status_code}"
        assert "demo workspace" in response.json()["detail"].lower()

    # Core evaluation flows and read-only sandbox visibility stay open.
    assert (await client.get("/api/v1/projects", headers=headers)).status_code == 200
    assert (await client.get("/api/v1/sandboxes", headers=headers)).status_code == 200
    assert (await client.get("/api/v1/sandboxes/presets")).status_code == 200
    incidents = await client.get("/api/v1/incidents", headers=headers)
    assert incidents.status_code == 200
    assert incidents.json()["total"] == 1
    incident_id = incidents.json()["items"][0]["incident_id"]
    assert (
        await client.get(f"/api/v1/incidents/{incident_id}", headers=headers)
    ).status_code == 200
    runs = await client.get(f"/api/v1/incidents/{incident_id}/runs", headers=headers)
    assert runs.status_code == 200
    assert runs.json()["items"][0]["pr_mode"] == "simulated"
    assert runs.json()["items"][0]["pr_url"] is None
    assert (
        await client.get(f"/api/v1/incidents/{incident_id}/trace", headers=headers)
    ).status_code == 200

    async with session_factory() as session:
        workspace = await session.get(Workspace, UUID(workspace_id))
        assert workspace is not None and workspace.is_demo is True


@pytest.mark.asyncio
async def test_real_workspace_allows_external_configuration(
    client: httpx.AsyncClient,
    session_factory: SessionFactory,
    settings_override: Settings,
) -> None:
    user, _, _ = await _sign_in(session_factory)
    async with session_factory() as session:
        workspace = Workspace(
            name="Real Workspace", slug=f"real-{uuid4().hex[:8]}", owner_id=user.id
        )
        session.add(workspace)
        await session.flush()
        session.add(WorkspaceMember(workspace_id=workspace.id, user_id=user.id, role="owner"))
        await session.commit()
        workspace_id = workspace.id

    token = create_session_token(user.id, workspace_id, settings_override)
    headers = {"Authorization": f"Bearer {token}"}

    response = await client.post(
        "/api/v1/integrations/vcs",
        headers=headers,
        json={
            "name": "pat",
            "provider": "github",
            "api_url": "https://api.github.com",
            "token": "ghp_x",
        },
    )
    assert response.status_code == 201, response.text
    project = await client.post(
        "/api/v1/projects", headers=headers, json={"name": "real", "repo_url": "acme/widgets"}
    )
    assert project.status_code == 201


@pytest.mark.asyncio
async def test_demo_simulate_queue_guard_returns_429(
    client: httpx.AsyncClient,
    test_app: FastAPI,
    session_factory: SessionFactory,
    settings_override: Settings,
) -> None:
    test_app.state.settings.enable_demo_endpoints = True
    test_app.state.remediation_service = _NullService()
    _, headers, _ = await _sign_in(session_factory)
    created = await client.post(DEMO_URL, headers=headers)
    workspace_id = UUID(created.json()["workspace_id"])

    # The seeded sample run is already at the review gate, so a new injection
    # is allowed and its run starts queued.
    first = await client.post("/api/v1/demo/simulate", headers=headers, json={"scenario": "fx"})
    assert first.status_code == 202, first.text

    async with session_factory() as session:
        run = RemediationRun(
            run_id=uuid4().hex,
            workspace_id=workspace_id,
            incident_id=first.json()["incident_id"],
            thread_id=uuid4().hex,
            status="running",
        )
        session.add(run)
        await session.commit()

    blocked = await client.post(
        "/api/v1/demo/simulate", headers=headers, json={"scenario": "inventory"}
    )
    assert blocked.status_code == 429
    assert "already queued or running" in blocked.json()["detail"]


@pytest.mark.asyncio
async def test_demo_queued_run_starts_simulated_before_pr_stage(
    client: httpx.AsyncClient,
    session_factory: SessionFactory,
    settings_override: Settings,
) -> None:
    from app.orchestrator.service import RemediationService

    _, headers, _ = await _sign_in(session_factory)
    created = await client.post(DEMO_URL, headers=headers)
    workspace_id = UUID(created.json()["workspace_id"])
    async with session_factory() as session:
        for incident_id in ("demo-queued-sim", "demo-queued-real"):
            session.add(
                Incident(
                    incident_id=incident_id,
                    workspace_id=workspace_id,
                    fingerprint=f"{incident_id}-fp",
                    source="sentry",
                    exception_type="TypeError",
                    error_summary="pending",
                    scrubbed_payload={},
                    status="escalated",
                )
            )
        await session.commit()

    settings_override.demo_open_real_pr = False
    service = RemediationService(
        settings=settings_override, session_factory=session_factory, redis=None
    )
    try:
        simulated_id, created_run = await service.enqueue_run("demo-queued-sim")
        assert created_run is True and simulated_id is not None
        async with session_factory() as session:
            simulated = await session.get(RemediationRun, simulated_id)
        assert simulated is not None
        assert simulated.status == "queued"
        assert simulated.pr_mode == "simulated"

        settings_override.demo_open_real_pr = True
        real_id, created_run = await service.enqueue_run("demo-queued-real")
        assert created_run is True and real_id is not None
        async with session_factory() as session:
            real = await session.get(RemediationRun, real_id)
        assert real is not None
        assert real.pr_mode == "real"
    finally:
        service.close()


class _NullService:
    """Minimal remediation service: the background task must not run a graph."""

    async def enqueue(self, incident_id: str) -> str:
        return uuid4().hex

    async def run(self, incident_id: str, run_id: str | None = None) -> None:
        return None


@pytest.mark.asyncio
async def test_demo_simulate_needs_configured_repo_in_demo_workspace(
    client: httpx.AsyncClient,
    test_app: FastAPI,
    session_factory: SessionFactory,
    settings_override: Settings,
) -> None:
    test_app.state.settings.enable_demo_endpoints = True
    _, headers, _ = await _sign_in(session_factory)
    created = await client.post(DEMO_URL, headers=headers)
    project_id = created.json()["project_id"]

    # The demo project resolves to the bundled demo repository, so ingestion works.
    response = await client.post(
        "/api/v1/demo/simulate",
        headers=headers,
        json={"scenario": "promo", "project_id": project_id, "auto_start": False},
    )
    assert response.status_code == 202, response.text


@pytest.mark.asyncio
async def test_showcase_pr_url_is_returned_for_simulated_runs_only(
    client: httpx.AsyncClient,
    test_app: FastAPI,
    session_factory: SessionFactory,
    settings_override: Settings,
) -> None:
    showcase = "https://github.com/haiser1/verifix-demo-target/pull/2"
    test_app.state.settings.demo_showcase_pr_url = showcase
    _, headers, _ = await _sign_in(session_factory)
    created = await client.post(DEMO_URL, headers=headers)
    project_id = created.json()["project_id"]

    incidents = await client.get("/api/v1/incidents", headers=headers)
    incident_id = incidents.json()["items"][0]["incident_id"]
    runs = await client.get(f"/api/v1/incidents/{incident_id}/runs", headers=headers)
    run = runs.json()["items"][0]
    assert run["pr_mode"] == "simulated"
    assert run["showcase_pr_url"] == showcase
    assert run["queue_max_concurrent"] == test_app.state.settings.queue_max_concurrent
    # The showcase link is never written into pr_url.
    assert run["pr_url"] is None
    async with session_factory() as session:
        stored = await session.get(RemediationRun, run["run_id"])
    assert stored is not None
    assert stored.pr_url is None

    # A real run does not get the demo showcase link.
    async with session_factory() as session:
        session.add(
            RemediationRun(
                run_id="real-run-1",
                workspace_id=UUID(created.json()["workspace_id"]),
                incident_id=incident_id,
                thread_id="real-run-1",
                status="resolved",
                pr_mode="real",
                pr_url="https://github.com/acme/widgets/pull/5",
            )
        )
        await session.commit()
    runs = await client.get(f"/api/v1/incidents/{incident_id}/runs", headers=headers)
    real = next(item for item in runs.json()["items"] if item["run_id"] == "real-run-1")
    assert real["showcase_pr_url"] is None
    assert real["pr_url"] == "https://github.com/acme/widgets/pull/5"

    # The demo project id is exposed for the seeded trigger UI.
    assert project_id


@pytest.mark.asyncio
async def test_showcase_pr_url_is_absent_without_configuration(
    client: httpx.AsyncClient,
    session_factory: SessionFactory,
    settings_override: Settings,
) -> None:
    _, headers, _ = await _sign_in(session_factory)
    await client.post(DEMO_URL, headers=headers)
    incidents = await client.get("/api/v1/incidents", headers=headers)
    incident_id = incidents.json()["items"][0]["incident_id"]
    runs = await client.get(f"/api/v1/incidents/{incident_id}/runs", headers=headers)
    assert runs.json()["items"][0]["showcase_pr_url"] is None


def test_showcase_url_is_validated_conservatively() -> None:
    assert Settings(demo_showcase_pr_url="").validated_demo_showcase_pr_url is None
    assert Settings(demo_showcase_pr_url="   ").validated_demo_showcase_pr_url is None
    assert Settings(demo_showcase_pr_url="not-a-url").validated_demo_showcase_pr_url is None
    assert (
        Settings(demo_showcase_pr_url="javascript:alert(1)").validated_demo_showcase_pr_url is None
    )
    assert (
        Settings(
            demo_showcase_pr_url="https://gitlab.com/a/b/pull/1"
        ).validated_demo_showcase_pr_url
        is None
    )
    assert (
        Settings(
            demo_showcase_pr_url="https://github.com/a/b/issues/1"
        ).validated_demo_showcase_pr_url
        is None
    )
    assert (
        Settings(
            demo_showcase_pr_url="https://github.com/a/b/pull/abc"
        ).validated_demo_showcase_pr_url
        is None
    )
    valid = "https://github.com/haiser1/verifix-demo-target/pull/2"
    assert Settings(demo_showcase_pr_url=valid).validated_demo_showcase_pr_url == valid


def test_demo_open_real_pr_defaults_to_false() -> None:
    assert Settings().demo_open_real_pr is False
    assert Settings(demo_open_real_pr=True).demo_open_real_pr is True


def test_demo_repo_url_is_the_bundled_target() -> None:
    from app.api.workspaces import DEMO_REPO_URL, DEMO_SERVICE_NAME

    assert DEMO_SERVICE_NAME == "orders-api"
    assert DEMO_REPO_URL.endswith("verifix-demo-target")


@pytest.mark.asyncio
async def test_demo_workspace_repairs_a_stale_base_commit(
    client: httpx.AsyncClient,
    session_factory: SessionFactory,
    settings_override: Settings,
) -> None:
    """A demo workspace seeded before the pin existed must repair itself.

    The demo target's default branch has the seeded bug fixed, so an incident
    pinned to HEAD reproduces nothing. The seed only runs once per workspace, so
    the stale pin is repaired on access instead of in a data migration.
    """
    _, headers, _ = await _sign_in(session_factory)
    created = await client.post(DEMO_URL, headers=headers)
    assert created.status_code == 201, created.text
    workspace_id = UUID(created.json()["workspace_id"])

    # Simulate a workspace seeded by an older release.
    async with session_factory() as session:
        incident = await session.scalar(
            select(Incident).where(
                Incident.workspace_id == workspace_id,
                Incident.fingerprint == DEMO_FINGERPRINT,
            )
        )
        assert incident is not None
        incident.base_commit = "HEAD"
        await session.commit()

    repaired = await client.post(DEMO_URL, headers=headers)
    assert repaired.status_code == 201, repaired.text

    async with session_factory() as session:
        incident = await session.scalar(
            select(Incident).where(
                Incident.workspace_id == workspace_id,
                Incident.fingerprint == DEMO_FINGERPRINT,
            )
        )

    assert incident is not None
    assert incident.base_commit != "HEAD"

    # The repair is idempotent: a second call keeps the pinned commit.
    again = await client.post(DEMO_URL, headers=headers)
    assert again.status_code == 201
    async with session_factory() as session:
        incident = await session.scalar(
            select(Incident).where(
                Incident.workspace_id == workspace_id,
                Incident.fingerprint == DEMO_FINGERPRINT,
            )
        )
    assert incident is not None
    assert incident.base_commit == DEMO_BASE_COMMIT


@pytest.mark.asyncio
async def test_demo_incident_is_pinned_to_the_commit_with_the_bug(
    client: httpx.AsyncClient,
    session_factory: SessionFactory,
    settings_override: Settings,
) -> None:
    """The demo target's default branch has the seeded bug fixed.

    Cloning HEAD would make the reproduction test pass instead of failing, so
    the seeded incident must point at the commit that still has the bug.
    """
    _, headers, _ = await _sign_in(session_factory)
    created = await client.post(DEMO_URL, headers=headers)
    assert created.status_code == 201, created.text
    workspace_id = UUID(created.json()["workspace_id"])

    async with session_factory() as session:
        incident = await session.scalar(
            select(Incident).where(
                Incident.workspace_id == workspace_id,
                Incident.fingerprint == DEMO_FINGERPRINT,
            )
        )

    assert incident is not None
    assert incident.base_commit == DEMO_BASE_COMMIT
    assert incident.base_commit != "HEAD"
