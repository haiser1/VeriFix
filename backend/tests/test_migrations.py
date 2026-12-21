"""Coverage for the Alembic revision chain.

The chain must build the schema from scratch, upgrade a database created by an
earlier release, and copy legacy integration rows into the hub/spoke schema.
"""

from __future__ import annotations

from pathlib import Path

import pytest
import sqlalchemy as sa
from alembic import command
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.core.security import decrypt_secret, encrypt_secret
from app.db_migrations import alembic_config
from app.models.integrations import (
    LlmIntegration,
    ObservabilityIntegration,
    Project,
    VcsIntegration,
)

LEGACY_SCHEMA = """
CREATE TABLE project_integrations (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    repo_url TEXT NOT NULL,
    default_branch TEXT NOT NULL,
    is_active INTEGER NOT NULL,
    encrypted_github_token TEXT,
    observability_provider TEXT NOT NULL,
    observability_api_url TEXT,
    encrypted_observability_token TEXT,
    encrypted_webhook_secret TEXT,
    llm_provider TEXT,
    llm_model TEXT,
    encrypted_llm_api_key TEXT,
    created_at TEXT,
    updated_at TEXT
)
"""


def _upgrade(url: str) -> None:
    """Run the whole revision chain against a database URL."""
    command.upgrade(alembic_config(url), "head")


def _tables(url: str) -> set[str]:
    engine = sa.create_engine(url)
    try:
        return set(sa.inspect(engine).get_table_names())
    finally:
        engine.dispose()


def _columns(url: str, table: str) -> set[str]:
    engine = sa.create_engine(url)
    try:
        return {column["name"] for column in sa.inspect(engine).get_columns(table)}
    finally:
        engine.dispose()


def _indexes(url: str, table: str) -> set[str]:
    engine = sa.create_engine(url)
    try:
        return {str(index["name"]) for index in sa.inspect(engine).get_indexes(table)}
    finally:
        engine.dispose()


@pytest.mark.asyncio
async def test_chain_creates_the_full_schema(tmp_path: Path) -> None:
    url = f"sqlite:///{tmp_path / 'chain.db'}"
    _upgrade(url)

    tables = _tables(url)
    assert {
        "users",
        "workspaces",
        "workspace_members",
        "projects",
        "incidents",
        "remediation_runs",
        "remediation_events",
        "sandbox_profiles",
        "vcs_integrations",
        "observability_integrations",
        "llm_integrations",
        "notification_integrations",
        "alembic_version",
    } <= tables

    assert "sandbox_profile_id" in _columns(url, "projects")
    assert "auto_remediate" in _columns(url, "projects")
    assert "failure_reason" in _columns(url, "incidents")
    assert "last_run_id" in _columns(url, "incidents")
    assert "generation_mode" in _columns(url, "sandbox_profiles")
    assert "package_manager" in _columns(url, "sandbox_profiles")
    assert "manifest_files" in _columns(url, "sandbox_profiles")
    assert "language_packages" in _columns(url, "sandbox_profiles")
    assert {"last_tested_at", "last_test_status"} <= _columns(url, "notification_integrations")
    assert {"auth_mode", "installation_id", "account_login", "account_type"} <= _columns(
        url, "vcs_integrations"
    )
    assert {
        "auth_mode",
        "installation_uuid",
        "org_slug",
        "encrypted_refresh_token",
        "token_expires_at",
    } <= _columns(url, "observability_integrations")
    assert "workspace_id" in _columns(url, "projects")
    assert "workspace_id" in _columns(url, "incidents")
    assert "is_demo" in _columns(url, "workspaces")
    assert "is_demo" in _columns(url, "projects")
    assert {"pr_mode", "pr_title", "pr_body", "is_draft"} <= _columns(url, "remediation_runs")
    assert "ix_projects_sandbox_profile_id" in _indexes(url, "projects")


@pytest.mark.asyncio
async def test_demo_revision_keeps_existing_rows_real(tmp_path: Path) -> None:
    """A run written before the demo revision keeps pr_mode = 'real'."""
    url = f"sqlite:///{tmp_path / 'demo_upgrade.db'}"
    command.upgrade(alembic_config(url), "0003_legacy_integration_data")

    engine = sa.create_engine(url)
    try:
        with engine.begin() as connection:
            connection.execute(
                sa.text(
                    "INSERT INTO remediation_runs ("
                    "run_id, incident_id, thread_id, status, attempt_count,"
                    " confidence_score, failure_reason, event_count, created_at,"
                    " updated_at, workspace_id) VALUES ('run-legacy',"
                    " 'incident-1', 'thread-1', 'awaiting_approval', 1, 0.9, '',"
                    " 2, '2026-01-01', '2026-01-01',"
                    " '00000000000000000000000000000002')"
                )
            )
    finally:
        engine.dispose()

    _upgrade(url)

    engine = sa.create_engine(url)
    try:
        with engine.connect() as connection:
            row = connection.execute(
                sa.text(
                    "SELECT pr_mode, pr_url, is_draft FROM remediation_runs"
                    " WHERE run_id = 'run-legacy'"
                )
            ).one()
            workspace_demo = connection.execute(
                sa.text("SELECT is_demo FROM workspaces WHERE slug = 'default'")
            ).scalar_one()
    finally:
        engine.dispose()

    assert row[0] == "real"
    assert row[1] is None
    assert row[2] in (0, False)
    assert workspace_demo in (0, False)


@pytest.mark.asyncio
async def test_chain_is_idempotent(tmp_path: Path) -> None:
    url = f"sqlite:///{tmp_path / 'idempotent.db'}"
    _upgrade(url)
    _upgrade(url)

    engine = sa.create_engine(url)
    try:
        with engine.connect() as connection:
            revision = connection.execute(
                sa.text("SELECT version_num FROM alembic_version")
            ).scalar()
    finally:
        engine.dispose()
    assert revision == "0005_project_unique_scope"


@pytest.mark.asyncio
async def test_chain_upgrades_a_database_created_by_an_earlier_release(
    tmp_path: Path,
) -> None:
    url = f"sqlite:///{tmp_path / 'legacy.db'}"
    engine = sa.create_engine(url)
    try:
        with engine.begin() as connection:
            connection.execute(sa.text(LEGACY_SCHEMA))
            connection.execute(
                sa.text(
                    "CREATE TABLE projects ("
                    "id TEXT PRIMARY KEY, name TEXT, repo_url TEXT, updated_at TEXT)"
                )
            )
            connection.execute(
                sa.text(
                    "INSERT INTO projects (id, name, repo_url) VALUES ('p1', 'Legacy', 'acme/x')"
                )
            )
    finally:
        engine.dispose()

    _upgrade(url)

    assert "sandbox_profile_id" in _columns(url, "projects")
    assert "auto_remediate" in _columns(url, "projects")
    assert "workspace_id" in _columns(url, "projects")
    assert "ix_projects_sandbox_profile_id" in _indexes(url, "projects")
    # The default workspace and its system owner are created for legacy rows.
    assert {"users", "workspaces", "workspace_members"} <= _tables(url)


@pytest.mark.asyncio
async def test_chain_backfills_legacy_rows_into_the_default_workspace(
    tmp_path: Path,
) -> None:
    url = f"sqlite:///{tmp_path / 'backfill.db'}"
    engine = sa.create_engine(url)
    try:
        with engine.begin() as connection:
            connection.execute(
                sa.text(
                    "CREATE TABLE projects ("
                    "id TEXT PRIMARY KEY, name TEXT, repo_url TEXT, updated_at TEXT)"
                )
            )
            connection.execute(
                sa.text(
                    "INSERT INTO projects (id, name, repo_url)"
                    " VALUES ('p1', 'Legacy', 'acme/legacy')"
                )
            )
    finally:
        engine.dispose()

    _upgrade(url)

    engine = sa.create_engine(url)
    try:
        with engine.connect() as connection:
            project_row = connection.execute(
                sa.text("SELECT workspace_id FROM projects WHERE id = 'p1'")
            ).first()
            user_count = connection.execute(sa.text("SELECT COUNT(*) FROM users")).scalar_one()
            workspace_slug = connection.execute(sa.text("SELECT slug FROM workspaces")).scalar_one()
            member_count = connection.execute(
                sa.text("SELECT COUNT(*) FROM workspace_members")
            ).scalar_one()
    finally:
        engine.dispose()

    assert project_row is not None
    stored = str(project_row[0]).replace("-", "")
    assert stored == "00000000000000000000000000000002"
    assert user_count == 1
    assert workspace_slug == "default"
    assert member_count == 1


@pytest.mark.asyncio
async def test_legacy_integration_rows_migrate_into_the_hub_spoke_schema(
    tmp_path: Path,
) -> None:
    db_path = tmp_path / "legacy_rows.db"
    url = f"sqlite:///{db_path}"
    vcs_token = encrypt_secret("ghp_legacy_token_9x2a")
    obs_token = encrypt_secret("sntr_legacy_token_abcd")
    llm_key = encrypt_secret("sk-legacy-llm-key-wxyz")

    engine = sa.create_engine(url)
    try:
        with engine.begin() as connection:
            connection.execute(sa.text(LEGACY_SCHEMA))
            connection.execute(
                sa.text(
                    "INSERT INTO project_integrations ("
                    "id, name, repo_url, default_branch, is_active,"
                    " encrypted_github_token, observability_provider,"
                    " observability_api_url, encrypted_observability_token,"
                    " encrypted_webhook_secret, llm_provider, llm_model,"
                    " encrypted_llm_api_key, created_at, updated_at"
                    ") VALUES (:id, :name, :repo_url, :default_branch, :is_active,"
                    " :encrypted_github_token, :observability_provider,"
                    " :observability_api_url, :encrypted_observability_token,"
                    " :encrypted_webhook_secret, :llm_provider, :llm_model,"
                    " :encrypted_llm_api_key, :created_at, :updated_at)"
                ),
                {
                    "id": "legacy-1",
                    "name": "Orders",
                    "repo_url": "acme/orders",
                    "default_branch": "main",
                    "is_active": 1,
                    "encrypted_github_token": vcs_token,
                    "observability_provider": "sentry",
                    "observability_api_url": "https://sentry.example.com",
                    "encrypted_observability_token": obs_token,
                    "encrypted_webhook_secret": None,
                    "llm_provider": "openai",
                    "llm_model": "gpt-4.1",
                    "encrypted_llm_api_key": llm_key,
                    "created_at": None,
                    "updated_at": None,
                },
            )
    finally:
        engine.dispose()

    _upgrade(url)

    async_engine = create_async_engine(f"sqlite+aiosqlite:///{db_path}")
    factory = async_sessionmaker(async_engine, expire_on_commit=False)
    try:
        async with factory() as session:
            projects = (await session.execute(sa.select(Project))).scalars().all()
            assert len(projects) == 1
            project = projects[0]
            assert project.repo_url == "acme/orders"
            assert project.service_name is None

            vcs = await session.get(VcsIntegration, project.vcs_integration_id)
            assert vcs is not None
            assert vcs.token_hint == "ghp_••••9x2a"
            assert decrypt_secret(vcs.encrypted_token or "") == "ghp_legacy_token_9x2a"

            obs = await session.get(ObservabilityIntegration, project.observability_integration_id)
            assert obs is not None
            assert obs.api_url == "https://sentry.example.com"
            assert obs.token_hint == "sntr••••abcd"

            llm = await session.get(LlmIntegration, project.llm_integration_id)
            assert llm is not None
            assert llm.reasoning_model == "gpt-4.1"
            assert llm.api_key_hint == "sk-l••••wxyz"
    finally:
        await async_engine.dispose()


@pytest.mark.asyncio
async def test_legacy_migration_skips_a_repo_that_already_exists(tmp_path: Path) -> None:
    db_path = tmp_path / "skip.db"
    url = f"sqlite:///{db_path}"
    engine = sa.create_engine(url)
    try:
        with engine.begin() as connection:
            connection.execute(sa.text(LEGACY_SCHEMA))
            connection.execute(
                sa.text(
                    "INSERT INTO project_integrations ("
                    "id, name, repo_url, default_branch, is_active, observability_provider)"
                    " VALUES ('legacy-1', 'Orders', 'acme/orders', 'main', 1, 'sentry')"
                )
            )
    finally:
        engine.dispose()

    # First run creates the hub row, a second run must not duplicate it.
    _upgrade(url)
    _upgrade(url)

    async_engine = create_async_engine(f"sqlite+aiosqlite:///{db_path}")
    factory = async_sessionmaker(async_engine, expire_on_commit=False)
    try:
        async with factory() as session:
            projects = (await session.execute(sa.select(Project))).scalars().all()
            assert len(projects) == 1
    finally:
        await async_engine.dispose()


@pytest.mark.asyncio
async def test_chain_is_a_noop_without_a_legacy_table(tmp_path: Path) -> None:
    url = f"sqlite:///{tmp_path / 'empty.db'}"
    _upgrade(url)
    assert "project_integrations" not in _tables(url)
