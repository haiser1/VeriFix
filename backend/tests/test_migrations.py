from __future__ import annotations

from pathlib import Path

import pytest
from sqlalchemy import func, inspect, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.core.security import decrypt_secret, encrypt_secret
from app.db import Base
from app.migrations import ensure_schema_compatibility, migrate_legacy_integrations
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


@pytest.mark.asyncio
async def test_legacy_integration_rows_migrate_idempotently(tmp_path: Path) -> None:
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'migration.db'}")
    vcs_token = encrypt_secret("ghp_legacy_token_9x2a")
    obs_token = encrypt_secret("sntr_legacy_token_abcd")
    llm_key = encrypt_secret("sk-legacy-llm-key-wxyz")

    try:
        async with engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)
            await connection.exec_driver_sql(LEGACY_SCHEMA)
            await connection.exec_driver_sql(
                """
                INSERT INTO project_integrations (
                    id, name, repo_url, default_branch, is_active,
                    encrypted_github_token, observability_provider,
                    observability_api_url, encrypted_observability_token,
                    encrypted_webhook_secret, llm_provider, llm_model,
                    encrypted_llm_api_key, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    "legacy-1",
                    "Orders",
                    "acme/orders",
                    "main",
                    1,
                    vcs_token,
                    "sentry",
                    "https://sentry.example.com",
                    obs_token,
                    None,
                    "openai",
                    "gpt-4.1",
                    llm_key,
                    None,
                    None,
                ),
            )

        async with engine.begin() as connection:
            assert await connection.run_sync(migrate_legacy_integrations) == 1
        async with engine.begin() as connection:
            assert await connection.run_sync(migrate_legacy_integrations) == 0

        factory = async_sessionmaker(engine, expire_on_commit=False)
        async with factory() as session:
            projects = (await session.execute(select(Project))).scalars().all()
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

            assert await session.scalar(select(func.count()).select_from(VcsIntegration)) == 1
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_schema_compatibility_adds_project_sandbox_column(
    tmp_path: Path,
) -> None:
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'project.db'}")
    try:
        async with engine.begin() as connection:
            await connection.exec_driver_sql("CREATE TABLE projects (id TEXT PRIMARY KEY)")
            await connection.run_sync(ensure_schema_compatibility)
            await connection.run_sync(ensure_schema_compatibility)
        async with engine.connect() as connection:
            names = {
                column["name"]
                for column in await connection.run_sync(
                    lambda sync: inspect(sync).get_columns("projects")
                )
            }
            indexes = {
                index["name"]
                for index in await connection.run_sync(
                    lambda sync: inspect(sync).get_indexes("projects")
                )
            }
        assert "sandbox_profile_id" in names
        assert "auto_remediate" in names
        assert "ix_projects_sandbox_profile_id" in indexes
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_schema_compatibility_adds_notification_test_columns(
    tmp_path: Path,
) -> None:
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'notify.db'}")
    try:
        async with engine.begin() as connection:
            await connection.exec_driver_sql(
                "CREATE TABLE notification_integrations (id TEXT PRIMARY KEY)"
            )
            await connection.run_sync(ensure_schema_compatibility)
            await connection.run_sync(ensure_schema_compatibility)
        async with engine.connect() as connection:
            names = {
                column["name"]
                for column in await connection.run_sync(
                    lambda sync: inspect(sync).get_columns("notification_integrations")
                )
            }
        assert {"last_tested_at", "last_test_status"} <= names
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_migration_noop_without_legacy_table(tmp_path: Path) -> None:
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'empty.db'}")
    try:
        async with engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)
            assert await connection.run_sync(migrate_legacy_integrations) == 0
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_schema_compatibility_adds_phase3_incident_columns(
    tmp_path: Path,
) -> None:
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'legacy.db'}")
    try:
        async with engine.begin() as connection:
            await connection.exec_driver_sql(
                "CREATE TABLE incidents (incident_id TEXT PRIMARY KEY)"
            )
            await connection.run_sync(ensure_schema_compatibility)
            await connection.run_sync(ensure_schema_compatibility)
        async with engine.connect() as connection:
            names = {
                column["name"]
                for column in await connection.run_sync(
                    lambda sync: inspect(sync).get_columns("incidents")
                )
            }
        assert {"failure_reason", "last_run_id"} <= names
    finally:
        await engine.dispose()
