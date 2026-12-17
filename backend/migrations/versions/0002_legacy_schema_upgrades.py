"""Bring databases created before the current schema up to date.

Revision ID: 0002_legacy_schema_upgrades
Revises: 0001_core_schema
Create Date: 2026-12-17

Adds the columns, indexes, and constraints that later releases introduced to
databases created by an earlier release. Every step is skipped when the target
database already has it, so this revision is safe to run on a fresh install.
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from datetime import UTC, datetime

import sqlalchemy as sa
from alembic import op
from sqlalchemy import text

from migrations.helpers import (
    add_column_if_missing,
    column_names,
    create_index_if_missing,
    table_exists,
    workspace_id_value,
)
from migrations.schema_columns import TABLE_COLUMNS
from migrations.tenant_tables import users, workspace_members, workspaces

revision: str = "0002_legacy_schema_upgrades"
down_revision: str | None = "0001_core_schema"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

SYSTEM_USER_ID = uuid.UUID("00000000-0000-0000-0000-000000000001")
DEFAULT_WORKSPACE_ID = uuid.UUID("00000000-0000-0000-0000-000000000002")
DEFAULT_WORKSPACE_SLUG = "default"
DEFAULT_WORKSPACE_NAME = "Default Workspace"
SYSTEM_GITHUB_USER_ID = 0

WORKSPACE_COLUMN_TABLES = (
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

NOT_NULL_WORKSPACE_TABLES = (
    "projects",
    "incidents",
    "remediation_runs",
    "remediation_events",
    "vcs_integrations",
    "observability_integrations",
    "llm_integrations",
    "notification_integrations",
)


def upgrade() -> None:
    _add_missing_columns()
    _allow_null_repo_url()
    _add_workspace_columns()
    _ensure_default_workspace()
    _backfill_workspace_ids()
    _enforce_workspace_constraints()
    _ensure_integration_indexes()
    _ensure_sandbox_profile_manifest_hash()
    _ensure_project_sandbox_reference()
    _ensure_incident_fingerprint_scope()


def _add_missing_columns() -> None:
    """Add every column the current schema has and the database does not."""
    for table, columns in TABLE_COLUMNS.items():
        if not table_exists(table):
            continue
        for column in columns:
            add_column_if_missing(table, column)


def _allow_null_repo_url() -> None:
    """Projects created during onboarding may have no repository yet."""
    if not table_exists("projects"):
        return
    inspector = sa.inspect(op.get_bind())
    column = next(
        (item for item in inspector.get_columns("projects") if item["name"] == "repo_url"),
        None,
    )
    if column is None or column.get("nullable", True):
        return
    if op.get_bind().dialect.name == "postgresql":
        op.execute("ALTER TABLE projects ALTER COLUMN repo_url DROP NOT NULL")


def _add_workspace_columns() -> None:
    """Add ``workspace_id`` to every tenant-owned table."""
    dialect = op.get_bind().dialect.name
    column_type = sa.String(length=32) if dialect == "sqlite" else sa.Uuid()
    for table in WORKSPACE_COLUMN_TABLES:
        add_column_if_missing(table, sa.Column("workspace_id", column_type, nullable=True))
        create_index_if_missing(f"ix_{table}_workspace_id", table, ["workspace_id"])


def _ensure_default_workspace() -> None:
    """Create the system owner and default workspace when they are missing."""
    connection = op.get_bind()
    now = datetime.now(UTC)

    user_exists = connection.execute(
        sa.select(users.c.id).where(users.c.id == SYSTEM_USER_ID).limit(1)
    ).first()
    if user_exists is None:
        connection.execute(
            users.insert().values(
                id=SYSTEM_USER_ID,
                github_user_id=SYSTEM_GITHUB_USER_ID,
                github_username="self-hosted",
                email=None,
                avatar_url=None,
                created_at=now,
                updated_at=now,
            )
        )

    workspace_exists = connection.execute(
        sa.select(workspaces.c.id)
        .where(
            sa.or_(
                workspaces.c.id == DEFAULT_WORKSPACE_ID,
                workspaces.c.slug == DEFAULT_WORKSPACE_SLUG,
            )
        )
        .limit(1)
    ).first()
    if workspace_exists is None:
        connection.execute(
            workspaces.insert().values(
                id=DEFAULT_WORKSPACE_ID,
                name=DEFAULT_WORKSPACE_NAME,
                slug=DEFAULT_WORKSPACE_SLUG,
                plan_tier="free",
                owner_id=SYSTEM_USER_ID,
                created_at=now,
                updated_at=now,
            )
        )

    membership_exists = connection.execute(
        sa.select(workspace_members.c.id)
        .where(
            workspace_members.c.workspace_id == DEFAULT_WORKSPACE_ID,
            workspace_members.c.user_id == SYSTEM_USER_ID,
        )
        .limit(1)
    ).first()
    if membership_exists is None:
        connection.execute(
            workspace_members.insert().values(
                id=uuid.uuid4(),
                workspace_id=DEFAULT_WORKSPACE_ID,
                user_id=SYSTEM_USER_ID,
                role="owner",
                joined_at=now,
            )
        )


def _backfill_workspace_ids() -> None:
    """Attach rows without a workspace to the default workspace."""
    connection = op.get_bind()
    for table in WORKSPACE_COLUMN_TABLES:
        if not table_exists(table):
            continue
        if "workspace_id" not in column_names(table):
            continue
        orphan = connection.execute(
            sa.text(f"SELECT 1 FROM {table} WHERE workspace_id IS NULL LIMIT 1")
        ).first()
        if orphan is None:
            continue
        # Reflect the table so the UUID column keeps its native type and the
        # value is bound as a UUID on PostgreSQL.
        reflected = sa.Table(table, sa.MetaData(), autoload_with=connection)
        connection.execute(
            reflected.update()
            .where(reflected.c.workspace_id.is_(None))
            .values(workspace_id=workspace_id_value(DEFAULT_WORKSPACE_ID, connection.dialect.name))
        )


def _enforce_workspace_constraints() -> None:
    """Make ``workspace_id`` mandatory and add the cascade foreign key."""
    connection = op.get_bind()
    if connection.dialect.name != "postgresql":
        return
    inspector = sa.inspect(connection)
    for table in NOT_NULL_WORKSPACE_TABLES:
        if not inspector.has_table(table):
            continue
        connection.execute(text(f"ALTER TABLE {table} ALTER COLUMN workspace_id SET NOT NULL"))
        foreign_keys = inspector.get_foreign_keys(table)
        if any(fk.get("constrained_columns") == ["workspace_id"] for fk in foreign_keys):
            continue
        connection.execute(
            text(
                f"ALTER TABLE {table} ADD CONSTRAINT fk_{table}_workspace_id"
                " FOREIGN KEY (workspace_id) REFERENCES workspaces (id) ON DELETE CASCADE"
            )
        )


def _ensure_integration_indexes() -> None:
    """Unique indexes for the connector installation identifiers."""
    connection = op.get_bind()
    for table, column in (
        ("vcs_integrations", "installation_id"),
        ("observability_integrations", "installation_uuid"),
    ):
        if not table_exists(table) or column not in column_names(table):
            continue
        index_name = f"ix_{table}_{column}"
        connection.execute(
            text(f"CREATE UNIQUE INDEX IF NOT EXISTS {index_name} ON {table} ({column})")
        )


def _ensure_sandbox_profile_manifest_hash() -> None:
    """Rename the old ``config_hash`` column to ``manifest_hash``."""
    if not table_exists("sandbox_profiles"):
        return
    names = column_names("sandbox_profiles")
    if "manifest_hash" in names:
        create_index_if_missing(
            "ix_sandbox_profiles_manifest_hash", "sandbox_profiles", ["manifest_hash"]
        )
        return
    if "config_hash" in names:
        op.alter_column(
            "sandbox_profiles",
            "config_hash",
            new_column_name="manifest_hash",
            existing_type=sa.String(length=64),
        )
    else:
        add_column_if_missing(
            "sandbox_profiles",
            sa.Column("manifest_hash", sa.String(length=64), nullable=False, server_default=""),
        )
    create_index_if_missing(
        "ix_sandbox_profiles_manifest_hash", "sandbox_profiles", ["manifest_hash"]
    )


def _ensure_project_sandbox_reference() -> None:
    """Index and constrain the project's link to a sandbox profile."""
    if not table_exists("projects"):
        return
    if "sandbox_profile_id" not in column_names("projects"):
        return
    create_index_if_missing("ix_projects_sandbox_profile_id", "projects", ["sandbox_profile_id"])
    connection = op.get_bind()
    if connection.dialect.name != "postgresql":
        return
    if not table_exists("sandbox_profiles"):
        return
    inspector = sa.inspect(connection)
    foreign_keys = inspector.get_foreign_keys("projects")
    if any(
        foreign_key.get("constrained_columns") == ["sandbox_profile_id"]
        for foreign_key in foreign_keys
    ):
        return
    connection.execute(
        text(
            "ALTER TABLE projects ADD CONSTRAINT fk_projects_sandbox_profile_id"
            " FOREIGN KEY (sandbox_profile_id) REFERENCES sandbox_profiles (id)"
            " ON DELETE SET NULL"
        )
    )


def _ensure_incident_fingerprint_scope() -> None:
    """Scope the incident fingerprint to a workspace instead of the whole table."""
    if not table_exists("incidents"):
        return
    names = column_names("incidents")
    if "workspace_id" not in names or "fingerprint" not in names:
        return
    connection = op.get_bind()
    inspector = sa.inspect(connection)
    for index in inspector.get_indexes("incidents"):
        if index.get("unique") and index.get("column_names") == ["fingerprint"]:
            connection.execute(text(f"DROP INDEX {index['name']}"))
    connection.execute(
        text(
            "CREATE UNIQUE INDEX IF NOT EXISTS uq_incidents_workspace_fingerprint"
            " ON incidents (workspace_id, fingerprint)"
        )
    )


def downgrade() -> None:
    """The upgrades are additive; downgrading leaves the extra columns in place."""
