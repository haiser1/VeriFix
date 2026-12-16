"""Tenant isolation: one workspace never sees another's rows."""

from __future__ import annotations

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import select

from app.config import Settings
from app.core.auth import create_session_token
from app.db import SessionFactory
from app.models import Incident, Project, User, VcsIntegration, Workspace, WorkspaceMember
from tests.conftest import make_sentry_payload


async def _make_workspace(
    session_factory: SessionFactory,
    slug: str,
) -> tuple[Workspace, User]:
    """Create one workspace with one member."""
    async with session_factory() as session:
        user = User(
            github_user_id=abs(hash(slug)) % 1_000_000 + 10_000,
            github_username=f"user-{slug}",
        )
        session.add(user)
        await session.flush()
        workspace = Workspace(name=slug, slug=slug, owner_id=user.id)
        session.add(workspace)
        await session.flush()
        session.add(
            WorkspaceMember(workspace_id=workspace.id, user_id=user.id, role="owner")
        )
        await session.commit()
        return workspace, user


def _auth_headers(
    user: User,
    workspace: Workspace,
    settings: Settings,
) -> dict[str, str]:
    token = create_session_token(user.id, workspace.id, settings)
    return {"Authorization": f"Bearer {token}"}


@pytest.mark.asyncio
async def test_projects_and_integrations_are_scoped_to_the_workspace(
    client: httpx.AsyncClient,
    test_app: FastAPI,
    session_factory: SessionFactory,
) -> None:
    settings = test_app.state.settings
    workspace_a, user_a = await _make_workspace(session_factory, "alpha")
    workspace_b, user_b = await _make_workspace(session_factory, "beta")

    headers_a = _auth_headers(user_a, workspace_a, settings)
    headers_b = _auth_headers(user_b, workspace_b, settings)

    created = await client.post(
        "/api/v1/integrations/vcs",
        headers=headers_a,
        json={"name": "Alpha GitHub", "provider": "github", "token": "ghp_alpha12345678"},
    )
    assert created.status_code == 201
    integration_a = created.json()["id"]

    project_a = await client.post(
        "/api/v1/projects",
        headers=headers_a,
        json={"name": "Alpha project", "repo_url": "alpha/orders"},
    )
    assert project_a.status_code == 201

    # The other workspace sees neither row.
    assert (await client.get("/api/v1/integrations/vcs", headers=headers_b)).json() == []
    assert (await client.get("/api/v1/projects", headers=headers_b)).json() == []

    # A direct fetch of the other workspace's row is a 404.
    assert (
        await client.get(f"/api/v1/integrations/vcs/{integration_a}", headers=headers_b)
    ).status_code == 404
    assert (
        await client.get(f"/api/v1/projects/{project_a.json()['id']}", headers=headers_b)
    ).status_code == 404

    # The owner still sees its own rows.
    assert len((await client.get("/api/v1/projects", headers=headers_a)).json()) == 1


@pytest.mark.asyncio
async def test_incidents_are_scoped_to_the_workspace(
    client: httpx.AsyncClient,
    test_app: FastAPI,
    session_factory: SessionFactory,
) -> None:
    settings = test_app.state.settings
    workspace_a, user_a = await _make_workspace(session_factory, "gamma")
    workspace_b, user_b = await _make_workspace(session_factory, "delta")
    headers_a = _auth_headers(user_a, workspace_a, settings)
    headers_b = _auth_headers(user_b, workspace_b, settings)

    async with session_factory() as session:
        session.add(
            Incident(
                incident_id="tenant-incident",
                workspace_id=workspace_a.id,
                fingerprint="tenant-fingerprint",
                source="sentry",
                exception_type="TypeError",
                error_summary="boom",
                scrubbed_payload={},
            )
        )
        await session.commit()

    listed = await client.get("/api/v1/incidents", headers=headers_b)
    assert listed.json()["items"] == []

    assert (
        await client.get("/api/v1/incidents/tenant-incident", headers=headers_b)
    ).status_code == 404
    assert (
        await client.get("/api/v1/incidents/tenant-incident", headers=headers_a)
    ).status_code == 200


@pytest.mark.asyncio
async def test_incidents_can_be_filtered_by_project(
    client: httpx.AsyncClient,
    test_app: FastAPI,
    session_factory: SessionFactory,
) -> None:
    settings = test_app.state.settings
    workspace_a, user_a = await _make_workspace(session_factory, "project-filter-a")
    workspace_b, user_b = await _make_workspace(session_factory, "project-filter-b")
    headers_a = _auth_headers(user_a, workspace_a, settings)

    async with session_factory() as session:
        repo_project = Project(
            workspace_id=workspace_a.id,
            name="Alpha orders",
            repo_url="alpha/orders",
            service_name="alpha-orders",
        )
        service_project = Project(
            workspace_id=workspace_a.id,
            name="Alpha billing",
            repo_url=None,
            service_name="alpha-billing",
        )
        foreign_project = Project(
            workspace_id=workspace_b.id,
            name="Beta orders",
            repo_url="beta/orders",
        )
        session.add_all([repo_project, service_project, foreign_project])
        await session.flush()
        repo_project_id = repo_project.id
        service_project_id = service_project.id
        foreign_project_id = foreign_project.id
        session.add_all(
            [
                Incident(
                    incident_id="repo-incident",
                    workspace_id=workspace_a.id,
                    fingerprint="repo-fingerprint",
                    source="sentry",
                    service_name="alpha-orders",
                    repo_url="alpha/orders",
                    exception_type="TypeError",
                    error_summary="repo",
                    scrubbed_payload={},
                ),
                Incident(
                    incident_id="service-incident",
                    workspace_id=workspace_a.id,
                    fingerprint="service-fingerprint",
                    source="sentry",
                    service_name="alpha-billing",
                    repo_url="env/default",
                    exception_type="TypeError",
                    error_summary="service",
                    scrubbed_payload={},
                ),
                Incident(
                    incident_id="foreign-incident",
                    workspace_id=workspace_b.id,
                    fingerprint="foreign-fingerprint",
                    source="sentry",
                    service_name="beta-orders",
                    repo_url="beta/orders",
                    exception_type="TypeError",
                    error_summary="foreign",
                    scrubbed_payload={},
                ),
            ]
        )
        await session.commit()

    by_repo = await client.get(
        "/api/v1/incidents",
        headers=headers_a,
        params={"project_id": str(repo_project_id)},
    )
    assert by_repo.status_code == 200
    assert by_repo.json()["total"] == 1
    assert by_repo.json()["items"][0]["incident_id"] == "repo-incident"

    by_service = await client.get(
        "/api/v1/incidents",
        headers=headers_a,
        params={"project_id": str(service_project_id)},
    )
    assert by_service.status_code == 200
    assert by_service.json()["total"] == 1
    assert by_service.json()["items"][0]["incident_id"] == "service-incident"

    hidden = await client.get(
        "/api/v1/incidents",
        headers=headers_a,
        params={"project_id": str(foreign_project_id)},
    )
    assert hidden.status_code == 404


@pytest.mark.asyncio
async def test_same_fingerprint_in_two_workspaces_makes_two_incidents(
    client: httpx.AsyncClient,
    test_app: FastAPI,
    session_factory: SessionFactory,
) -> None:
    """Two tenants reporting the same bug must not share one incident.

    The webhook endpoint has no session: it resolves the tenant from the
    project the payload names, then scopes the incident to that workspace.
    """
    workspace_a, _ = await _make_workspace(session_factory, "zeta")
    workspace_b, _ = await _make_workspace(session_factory, "eta")

    async with session_factory() as session:
        session.add_all(
            [
                Project(
                    workspace_id=workspace_a.id,
                    name="Alpha orders",
                    repo_url="alpha/orders",
                    service_name="alpha-orders",
                ),
                Project(
                    workspace_id=workspace_b.id,
                    name="Beta orders",
                    repo_url="beta/orders",
                    service_name="beta-orders",
                ),
            ]
        )
        await session.commit()

    payload = make_sentry_payload()

    first = await client.post(
        "/api/v1/webhooks/ingest?repo_url=alpha/orders", json=payload
    )
    second = await client.post(
        "/api/v1/webhooks/ingest?repo_url=beta/orders", json=payload
    )

    assert first.status_code == 202
    assert second.status_code == 202
    assert first.json()["incident_id"] != second.json()["incident_id"]
    assert first.json()["fingerprint"] == second.json()["fingerprint"]

    async with session_factory() as session:
        incidents = (await session.execute(select(Incident))).scalars().all()
    assert len(incidents) == 2
    assert {incident.workspace_id for incident in incidents} == {
        workspace_a.id,
        workspace_b.id,
    }


@pytest.mark.asyncio
async def test_single_tenant_mode_needs_no_session(
    client: httpx.AsyncClient,
    session_factory: SessionFactory,
) -> None:
    """Before any GitHub user signs in, the deployment is one tenant."""
    async with session_factory() as session:
        session.add(
            Project(
                name="Legacy project",
                repo_url="legacy/orders",
            )
        )
        await session.commit()

    listed = await client.get("/api/v1/projects")
    assert listed.status_code == 200
    assert len(listed.json()) == 1


@pytest.mark.asyncio
async def test_created_rows_carry_the_workspace(
    session_factory: SessionFactory,
) -> None:
    workspace, _ = await _make_workspace(session_factory, "epsilon")
    async with session_factory() as session:
        session.add(
            VcsIntegration(
                workspace_id=workspace.id,
                name="Scoped VCS",
                provider="github",
            )
        )
        await session.commit()
        owners = (await session.execute(select(VcsIntegration.workspace_id))).scalars().all()
    assert owners == [workspace.id]
