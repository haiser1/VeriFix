"""Idempotent data migration from the legacy flat integration table.

The current schema stores integrations in a ``Project`` hub plus four spoke
tables. Older deployments may still contain ``project_integrations``; this
migration copies each row into the hub/spoke model without invalidating the
existing Fernet ciphertext or deleting the legacy data.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

from sqlalchemy import Connection, MetaData, Table, insert, inspect, select

from app.core.security import (
    SecretDecryptionError,
    decrypt_secret,
    make_secret_hint,
)
from app.models.integrations import (
    LlmIntegration,
    ObservabilityIntegration,
    Project,
    VcsIntegration,
)

logger = logging.getLogger(__name__)

LEGACY_TABLE = "project_integrations"

_INCIDENT_COLUMN_UPGRADES = {
    "failure_reason": "TEXT NOT NULL DEFAULT ''",
    "last_run_id": "VARCHAR(32)",
}

_PROJECT_COLUMN_UPGRADES = {
    "sandbox_profile_id": "UUID",
    "auto_remediate": "BOOLEAN NOT NULL DEFAULT TRUE",
}

_SANDBOX_PROFILE_COLUMN_UPGRADES = {
    "generation_mode": "VARCHAR(24) NOT NULL DEFAULT 'auto_repo'",
    "package_manager": "VARCHAR(32) NOT NULL DEFAULT 'pip'",
    "manifest_files": "JSON NOT NULL DEFAULT '{}'",
    "language_packages": "JSON NOT NULL DEFAULT '[]'",
}

_NOTIFICATION_COLUMN_UPGRADES = {
    "last_tested_at": "TIMESTAMP WITH TIME ZONE",
    "last_test_status": "VARCHAR(16)",
}


def _add_missing_columns(
    connection: Connection,
    table: str,
    upgrades: dict[str, str],
) -> None:
    inspector = inspect(connection)
    if not inspector.has_table(table):
        return
    existing = {column["name"] for column in inspector.get_columns(table)}
    for name, definition in upgrades.items():
        if name in existing:
            continue
        connection.exec_driver_sql(f"ALTER TABLE {table} ADD COLUMN {name} {definition}")
        logger.info("Added missing %s.%s column", table, name)


def ensure_schema_compatibility(connection: Connection) -> None:
    """Add later-phase columns to databases created by an earlier release.

    ``create_all`` only creates missing tables, so existing tables keep their
    original columns. Add the columns remediation and sandbox persistence
    require without touching existing rows. Safe to run repeatedly.
    """
    _add_missing_columns(connection, "incidents", _INCIDENT_COLUMN_UPGRADES)
    _add_missing_columns(connection, "projects", _PROJECT_COLUMN_UPGRADES)
    _add_missing_columns(connection, "sandbox_profiles", _SANDBOX_PROFILE_COLUMN_UPGRADES)
    _add_missing_columns(connection, "notification_integrations", _NOTIFICATION_COLUMN_UPGRADES)
    _ensure_project_sandbox_reference(connection)
    _ensure_sandbox_profile_manifest_hash(connection)


def _ensure_sandbox_profile_manifest_hash(connection: Connection) -> None:
    """Rename/backfill ``manifest_hash`` for profiles created before repo-aware builds."""
    inspector = inspect(connection)
    if not inspector.has_table("sandbox_profiles"):
        return
    columns = {column["name"] for column in inspector.get_columns("sandbox_profiles")}
    if "manifest_hash" in columns:
        return
    if "config_hash" in columns:
        connection.exec_driver_sql(
            "ALTER TABLE sandbox_profiles RENAME COLUMN config_hash TO manifest_hash"
        )
    else:
        connection.exec_driver_sql(
            "ALTER TABLE sandbox_profiles ADD COLUMN manifest_hash VARCHAR(64) NOT NULL DEFAULT ''"
        )
    connection.exec_driver_sql(
        "CREATE INDEX IF NOT EXISTS ix_sandbox_profiles_manifest_hash "
        "ON sandbox_profiles (manifest_hash)"
    )


def _ensure_project_sandbox_reference(connection: Connection) -> None:
    inspector = inspect(connection)
    if not inspector.has_table("projects"):
        return
    columns = {column["name"] for column in inspector.get_columns("projects")}
    if "sandbox_profile_id" not in columns:
        return
    connection.exec_driver_sql(
        "CREATE INDEX IF NOT EXISTS ix_projects_sandbox_profile_id ON projects (sandbox_profile_id)"
    )
    if connection.dialect.name != "postgresql":
        return
    if not inspector.has_table("sandbox_profiles"):
        return
    foreign_keys = inspector.get_foreign_keys("projects")
    if any(
        foreign_key.get("constrained_columns") == ["sandbox_profile_id"]
        for foreign_key in foreign_keys
    ):
        return
    connection.exec_driver_sql(
        "ALTER TABLE projects ADD CONSTRAINT fk_projects_sandbox_profile_id "
        "FOREIGN KEY (sandbox_profile_id) REFERENCES sandbox_profiles (id) "
        "ON DELETE SET NULL"
    )


def migrate_legacy_integrations(connection: Connection) -> int:
    """Copy legacy integration rows into the five-table schema.

    Returns the number of projects created. Safe to run repeatedly: an existing
    ``projects.repo_url`` causes the legacy row to be skipped.
    """
    if not inspect(connection).has_table(LEGACY_TABLE):
        return 0

    legacy = Table(LEGACY_TABLE, MetaData(), autoload_with=connection)
    rows = connection.execute(select(legacy)).mappings().all()
    if not rows:
        return 0

    migrated = 0
    for row in rows:
        repo_url = _as_text(row.get("repo_url"))
        if not repo_url:
            continue
        existing = connection.execute(
            select(Project.__table__.c.id).where(Project.__table__.c.repo_url == repo_url)
        ).first()
        if existing is not None:
            continue

        now = datetime.now(UTC)
        project_id = uuid4()
        name = _as_text(row.get("name")) or repo_url
        links: dict[str, Any] = {
            "vcs_integration_id": None,
            "observability_integration_id": None,
            "llm_integration_id": None,
            "notification_integration_id": None,
        }

        github_token = _as_text(row.get("encrypted_github_token"))
        if github_token:
            integration_id = uuid4()
            connection.execute(
                insert(VcsIntegration).values(
                    id=integration_id,
                    name=f"{name} VCS",
                    provider="github",
                    api_url="https://api.github.com",
                    encrypted_token=github_token,
                    token_hint=_secret_hint(github_token, "vcs.token"),
                    created_at=now,
                    updated_at=now,
                )
            )
            links["vcs_integration_id"] = integration_id

        obs_token = _as_text(row.get("encrypted_observability_token"))
        obs_secret = _as_text(row.get("encrypted_webhook_secret"))
        obs_api_url = _as_text(row.get("observability_api_url"))
        if obs_token or obs_secret or obs_api_url:
            integration_id = uuid4()
            connection.execute(
                insert(ObservabilityIntegration).values(
                    id=integration_id,
                    name=f"{name} Observability",
                    provider=_as_text(row.get("observability_provider")) or "sentry",
                    api_url=obs_api_url,
                    encrypted_api_token=obs_token,
                    token_hint=_secret_hint(obs_token, "observability.api_token"),
                    encrypted_webhook_secret=obs_secret,
                    created_at=now,
                    updated_at=now,
                )
            )
            links["observability_integration_id"] = integration_id

        llm_key = _as_text(row.get("encrypted_llm_api_key"))
        llm_provider = _as_text(row.get("llm_provider"))
        llm_model = _as_text(row.get("llm_model"))
        if llm_key or llm_provider or llm_model:
            integration_id = uuid4()
            connection.execute(
                insert(LlmIntegration).values(
                    id=integration_id,
                    name=f"{name} LLM",
                    provider=llm_provider or "openai",
                    fast_model=llm_model or "",
                    reasoning_model=llm_model or "",
                    encrypted_api_key=llm_key,
                    api_key_hint=_secret_hint(llm_key, "llm.api_key"),
                    created_at=now,
                    updated_at=now,
                )
            )
            links["llm_integration_id"] = integration_id

        connection.execute(
            insert(Project).values(
                id=project_id,
                name=name,
                repo_url=repo_url,
                default_branch=_as_text(row.get("default_branch")) or "main",
                service_name=None,
                observability_project_slug=None,
                branch_prefix="fix/verifix-",
                confidence_threshold=0.85,
                test_command_override=None,
                is_active=bool(row.get("is_active", True)),
                created_at=now,
                updated_at=now,
                **links,
            )
        )
        migrated += 1

    if migrated:
        logger.info(
            "Migrated %s legacy integration project(s) into the five-table schema",
            migrated,
        )
    return migrated


def _as_text(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _secret_hint(ciphertext: str | None, field: str) -> str | None:
    if not ciphertext:
        return None
    try:
        hint = make_secret_hint(decrypt_secret(ciphertext))
    except SecretDecryptionError as exc:
        logger.warning(
            "Could not derive %s hint during legacy migration; rotate the secret: %s",
            field,
            exc,
        )
        return None
    return hint or None
