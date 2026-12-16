"""Idempotent data migration from the legacy flat integration table.

The current schema stores integrations in a ``Project`` hub plus four spoke
tables. Older deployments may still contain ``project_integrations``; this
migration copies each row into the hub/spoke model without invalidating the
existing Fernet ciphertext or deleting the legacy data.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from typing import Any, cast
from uuid import UUID, uuid4

from sqlalchemy import Connection, MetaData, Table, insert, inspect, select, update

from app.core.security import (
    SecretDecryptionError,
    decrypt_secret,
    make_secret_hint,
)
from app.core.tenancy import (
    DEFAULT_WORKSPACE_ID,
    DEFAULT_WORKSPACE_NAME,
    DEFAULT_WORKSPACE_SLUG,
    SYSTEM_GITHUB_USER_ID,
    SYSTEM_USER_ID,
)
from app.models.incident import Incident
from app.models.integrations import (
    LlmIntegration,
    NotificationIntegration,
    ObservabilityIntegration,
    Project,
    VcsIntegration,
)
from app.models.remediation import RemediationEvent, RemediationRun
from app.models.tenant import User, Workspace, WorkspaceMember, utcnow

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

_VCS_COLUMN_UPGRADES = {
    "auth_mode": "VARCHAR(24) NOT NULL DEFAULT 'manual_pat'",
    "installation_id": "BIGINT",
    "account_login": "VARCHAR(128)",
    "account_type": "VARCHAR(32)",
}

_OBSERVABILITY_COLUMN_UPGRADES = {
    "auth_mode": "VARCHAR(24) NOT NULL DEFAULT 'manual_token'",
    "installation_uuid": "VARCHAR(64)",
    "org_slug": "VARCHAR(128)",
    "encrypted_refresh_token": "TEXT",
    "token_expires_at": "TIMESTAMP WITH TIME ZONE",
}

# Tenant-owned tables gained ``workspace_id`` with the multi-tenant release.
_WORKSPACE_COLUMN_TABLES = (
    "projects",
    "incidents",
    "remediation_runs",
    "remediation_events",
    "sandbox_profiles",
    "vcs_integrations",
    "observability_integrations",
    "llm_integrations",
    "notification_integrations",
)

# TenantScopedMixin enforces NOT NULL on these tables; sandbox_profiles stays
# nullable so NULL doubles as a global preset.
_NOT_NULL_WORKSPACE_TABLES = (
    "projects",
    "incidents",
    "remediation_runs",
    "remediation_events",
    "vcs_integrations",
    "observability_integrations",
    "llm_integrations",
    "notification_integrations",
)

_WORKSPACE_TABLES: dict[str, Table] = {
    "projects": cast(Table, Project.__table__),
    "incidents": cast(Table, Incident.__table__),
    "remediation_runs": cast(Table, RemediationRun.__table__),
    "remediation_events": cast(Table, RemediationEvent.__table__),
    "vcs_integrations": cast(Table, VcsIntegration.__table__),
    "observability_integrations": cast(Table, ObservabilityIntegration.__table__),
    "llm_integrations": cast(Table, LlmIntegration.__table__),
    "notification_integrations": cast(Table, NotificationIntegration.__table__),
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
    _add_missing_columns(connection, "vcs_integrations", _VCS_COLUMN_UPGRADES)
    _add_missing_columns(connection, "observability_integrations", _OBSERVABILITY_COLUMN_UPGRADES)
    _ensure_projects_repo_url_nullable(connection)
    _ensure_tenant_tables(connection)
    _ensure_workspace_columns(connection)
    _backfill_workspace_ids(connection)
    _ensure_integration_indexes(connection)
    _ensure_project_sandbox_reference(connection)
    _ensure_sandbox_profile_manifest_hash(connection)
    _ensure_incident_fingerprint_scope(connection)


def _ensure_projects_repo_url_nullable(connection: Connection) -> None:
    """Allow projects created during onboarding before a repository is linked."""
    inspector = inspect(connection)
    if not inspector.has_table("projects"):
        return
    column = next(
        (item for item in inspector.get_columns("projects") if item["name"] == "repo_url"),
        None,
    )
    if column is None or column.get("nullable", True):
        return
    if connection.dialect.name == "postgresql":
        connection.exec_driver_sql(
            "ALTER TABLE projects ALTER COLUMN repo_url DROP NOT NULL"
        )
        return
    # shortcut: SQLite keeps NOT NULL on legacy projects.repo_url; fresh DBs allow NULL.
    logger.warning(
        "projects.repo_url remains NOT NULL on %s; recreate the database if needed",
        connection.dialect.name,
    )


def _ensure_incident_fingerprint_scope(connection: Connection) -> None:
    """Make the incident fingerprint unique per workspace, not globally.

    Two tenants can report the same stack trace; before this change the global
    unique index made the second tenant's incident collide with the first.
    """
    inspector = inspect(connection)
    if not inspector.has_table("incidents"):
        return
    columns = {column["name"] for column in inspector.get_columns("incidents")}
    if "workspace_id" not in columns or "fingerprint" not in columns:
        return
    for index in inspector.get_indexes("incidents"):
        if index.get("unique") and index.get("column_names") == ["fingerprint"]:
            connection.exec_driver_sql(f"DROP INDEX {index['name']}")
            logger.info("Dropped global unique index %s on incidents.fingerprint", index["name"])
    connection.exec_driver_sql(
        "CREATE UNIQUE INDEX IF NOT EXISTS uq_incidents_workspace_fingerprint "
        "ON incidents (workspace_id, fingerprint)"
    )


def _ensure_tenant_tables(connection: Connection) -> None:
    """Create the identity/workspace tables on databases predating tenancy."""
    for table in (User.__table__, Workspace.__table__, WorkspaceMember.__table__):
        cast(Table, table).create(connection, checkfirst=True)


def _ensure_default_workspace(connection: Connection) -> UUID:
    """Return the system workspace, creating the system user and membership."""
    _ensure_tenant_tables(connection)
    now = utcnow()
    workspace_row = connection.execute(
        select(Workspace.__table__.c.id).where(
            Workspace.__table__.c.id == DEFAULT_WORKSPACE_ID
        )
    ).first()
    if workspace_row is None:
        workspace_row = connection.execute(
            select(Workspace.__table__.c.id).where(
                Workspace.__table__.c.slug == DEFAULT_WORKSPACE_SLUG
            )
        ).first()
    if workspace_row is not None:
        workspace_id = workspace_row[0]
        if not isinstance(workspace_id, UUID):
            workspace_id = UUID(str(workspace_id))
    else:
        user_row = connection.execute(
            select(User.__table__.c.id).where(User.__table__.c.id == SYSTEM_USER_ID)
        ).first()
        if user_row is None:
            connection.execute(
                insert(User).values(
                    id=SYSTEM_USER_ID,
                    github_user_id=SYSTEM_GITHUB_USER_ID,
                    github_username="self-hosted",
                    email=None,
                    avatar_url=None,
                    created_at=now,
                    updated_at=now,
                )
            )
        connection.execute(
            insert(Workspace).values(
                id=DEFAULT_WORKSPACE_ID,
                name=DEFAULT_WORKSPACE_NAME,
                slug=DEFAULT_WORKSPACE_SLUG,
                plan_tier="free",
                owner_id=SYSTEM_USER_ID,
                created_at=now,
                updated_at=now,
            )
        )
        workspace_id = DEFAULT_WORKSPACE_ID

    membership = connection.execute(
        select(WorkspaceMember.__table__.c.id).where(
            WorkspaceMember.__table__.c.workspace_id == workspace_id,
            WorkspaceMember.__table__.c.user_id == SYSTEM_USER_ID,
        )
    ).first()
    if membership is None:
        connection.execute(
            insert(WorkspaceMember).values(
                id=uuid4(),
                workspace_id=workspace_id,
                user_id=SYSTEM_USER_ID,
                role="owner",
                joined_at=now,
            )
        )
    return workspace_id


def _ensure_workspace_columns(connection: Connection) -> None:
    """Add ``workspace_id`` to the tables that became tenant-owned."""
    column_type = "VARCHAR(32)" if connection.dialect.name == "sqlite" else "UUID"
    for table in _WORKSPACE_COLUMN_TABLES:
        _add_missing_columns(connection, table, {"workspace_id": column_type})
        inspector = inspect(connection)
        if not inspector.has_table(table):
            continue
        connection.exec_driver_sql(
            f"CREATE INDEX IF NOT EXISTS ix_{table}_workspace_id ON {table} (workspace_id)"
        )


def _has_orphan_rows(connection: Connection) -> bool:
    inspector = inspect(connection)
    for table in _WORKSPACE_COLUMN_TABLES:
        if table == "sandbox_profiles":
            continue
        if not inspector.has_table(table):
            continue
        columns = {column["name"] for column in inspector.get_columns(table)}
        if "workspace_id" not in columns:
            continue
        row = connection.exec_driver_sql(
            f"SELECT 1 FROM {table} WHERE workspace_id IS NULL LIMIT 1"
        ).first()
        if row is not None:
            return True
    return False


def _backfill_workspace_ids(connection: Connection) -> None:
    """Attach legacy rows to a default workspace so NOT NULL cannot fail."""
    if not _has_orphan_rows(connection):
        return
    workspace_id = _ensure_default_workspace(connection)
    for table_name in _WORKSPACE_COLUMN_TABLES:
        table = _WORKSPACE_TABLES.get(table_name)
        if table is None:
            continue
        if not inspect(connection).has_table(table_name):
            continue
        connection.execute(
            update(table)
            .where(table.c.workspace_id.is_(None))
            .values(workspace_id=workspace_id)
        )
        logger.info("Backfilled orphan %s rows into the default workspace", table_name)

    if connection.dialect.name != "postgresql":
        return
    for table_name in _NOT_NULL_WORKSPACE_TABLES:
        if not inspect(connection).has_table(table_name):
            continue
        connection.exec_driver_sql(
            f"ALTER TABLE {table_name} ALTER COLUMN workspace_id SET NOT NULL"
        )
        foreign_keys = inspect(connection).get_foreign_keys(table_name)
        if any(
            fk.get("constrained_columns") == ["workspace_id"] for fk in foreign_keys
        ):
            continue
        connection.exec_driver_sql(
            f"ALTER TABLE {table_name} ADD CONSTRAINT fk_{table_name}_workspace_id "
            "FOREIGN KEY (workspace_id) REFERENCES workspaces (id) ON DELETE CASCADE"
        )


def _ensure_integration_indexes(connection: Connection) -> None:
    inspector = inspect(connection)
    for table, column in (
        ("vcs_integrations", "installation_id"),
        ("observability_integrations", "installation_uuid"),
    ):
        if not inspector.has_table(table):
            continue
        columns = {item["name"] for item in inspector.get_columns(table)}
        if column not in columns:
            continue
        connection.exec_driver_sql(
            f"CREATE UNIQUE INDEX IF NOT EXISTS ix_{table}_{column} "
            f"ON {table} ({column})"
        )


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

    workspace_id = _ensure_default_workspace(connection)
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
                    workspace_id=workspace_id,
                    name=f"{name} VCS",
                    provider="github",
                    api_url="https://api.github.com",
                    auth_mode="manual_pat",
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
                    workspace_id=workspace_id,
                    name=f"{name} Observability",
                    provider=_as_text(row.get("observability_provider")) or "sentry",
                    api_url=obs_api_url,
                    auth_mode="manual_token",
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
                    workspace_id=workspace_id,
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
                workspace_id=workspace_id,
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
