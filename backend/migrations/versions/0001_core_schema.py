"""Create the VeriFix schema.

Revision ID: 0001_core_schema
Revises:
Create Date: 2026-12-17

Creates every table and index the application needs. Tables are created with
``if_not_exists`` so a database created by an earlier release (before Alembic)
can be stamped at this revision and upgraded without losing rows.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

from migrations.helpers import create_index_if_columns_present

revision: str = "0001_core_schema"
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "users",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("github_user_id", sa.BigInteger(), nullable=False),
        sa.Column("github_username", sa.String(length=64), nullable=False),
        sa.Column("email", sa.String(length=255), nullable=True),
        sa.Column("avatar_url", sa.String(length=512), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        if_not_exists=True,
    )
    create_index_if_columns_present(
        "ix_users_created_at",
        "users",
        ["created_at"],
        unique=False,
    )
    create_index_if_columns_present(
        "ix_users_github_user_id",
        "users",
        ["github_user_id"],
        unique=True,
    )

    op.create_table(
        "workspaces",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("name", sa.String(length=128), nullable=False),
        sa.Column("slug", sa.String(length=128), nullable=False),
        sa.Column("plan_tier", sa.String(length=32), nullable=False),
        sa.Column("owner_id", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["owner_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        if_not_exists=True,
    )
    create_index_if_columns_present(
        "ix_workspaces_created_at",
        "workspaces",
        ["created_at"],
        unique=False,
    )
    create_index_if_columns_present(
        "ix_workspaces_owner_id",
        "workspaces",
        ["owner_id"],
        unique=False,
    )
    create_index_if_columns_present(
        "ix_workspaces_slug",
        "workspaces",
        ["slug"],
        unique=True,
    )

    op.create_table(
        "workspace_members",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("workspace_id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("role", sa.String(length=24), nullable=False),
        sa.Column("joined_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["workspace_id"], ["workspaces.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("workspace_id", "user_id"),
        if_not_exists=True,
    )
    create_index_if_columns_present(
        "ix_workspace_members_user_id",
        "workspace_members",
        ["user_id"],
        unique=False,
    )
    create_index_if_columns_present(
        "ix_workspace_members_workspace_id",
        "workspace_members",
        ["workspace_id"],
        unique=False,
    )

    op.create_table(
        "vcs_integrations",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("name", sa.String(length=128), nullable=False),
        sa.Column("provider", sa.String(length=32), nullable=False),
        sa.Column("api_url", sa.String(length=512), nullable=False),
        sa.Column("auth_mode", sa.String(length=24), nullable=False),
        sa.Column("installation_id", sa.BigInteger(), nullable=True),
        sa.Column("account_login", sa.String(length=128), nullable=True),
        sa.Column("account_type", sa.String(length=32), nullable=True),
        sa.Column("encrypted_token", sa.Text(), nullable=True),
        sa.Column("token_hint", sa.String(length=32), nullable=True),
        sa.Column("last_tested_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_test_status", sa.String(length=16), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("workspace_id", sa.Uuid(), nullable=False),
        sa.ForeignKeyConstraint(["workspace_id"], ["workspaces.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        if_not_exists=True,
    )
    create_index_if_columns_present(
        "ix_vcs_integrations_created_at",
        "vcs_integrations",
        ["created_at"],
        unique=False,
    )
    create_index_if_columns_present(
        "ix_vcs_integrations_installation_id",
        "vcs_integrations",
        ["installation_id"],
        unique=True,
    )
    create_index_if_columns_present(
        "ix_vcs_integrations_workspace_id",
        "vcs_integrations",
        ["workspace_id"],
        unique=False,
    )

    op.create_table(
        "observability_integrations",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("name", sa.String(length=128), nullable=False),
        sa.Column("provider", sa.String(length=32), nullable=False),
        sa.Column("api_url", sa.String(length=512), nullable=True),
        sa.Column("logs_url", sa.String(length=512), nullable=True),
        sa.Column("org_slug", sa.String(length=128), nullable=True),
        sa.Column("auth_mode", sa.String(length=24), nullable=False),
        sa.Column("installation_uuid", sa.String(length=64), nullable=True),
        sa.Column("encrypted_refresh_token", sa.Text(), nullable=True),
        sa.Column("token_expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("encrypted_api_token", sa.Text(), nullable=True),
        sa.Column("token_hint", sa.String(length=32), nullable=True),
        sa.Column("encrypted_webhook_secret", sa.Text(), nullable=True),
        sa.Column("last_tested_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_test_status", sa.String(length=16), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("workspace_id", sa.Uuid(), nullable=False),
        sa.ForeignKeyConstraint(["workspace_id"], ["workspaces.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        if_not_exists=True,
    )
    create_index_if_columns_present(
        "ix_observability_integrations_created_at",
        "observability_integrations",
        ["created_at"],
        unique=False,
    )
    create_index_if_columns_present(
        "ix_observability_integrations_installation_uuid",
        "observability_integrations",
        ["installation_uuid"],
        unique=True,
    )
    create_index_if_columns_present(
        "ix_observability_integrations_workspace_id",
        "observability_integrations",
        ["workspace_id"],
        unique=False,
    )

    op.create_table(
        "llm_integrations",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("name", sa.String(length=128), nullable=False),
        sa.Column("provider", sa.String(length=32), nullable=False),
        sa.Column("base_url", sa.String(length=512), nullable=True),
        sa.Column("fast_model", sa.String(length=128), nullable=False),
        sa.Column("reasoning_model", sa.String(length=128), nullable=False),
        sa.Column("encrypted_api_key", sa.Text(), nullable=True),
        sa.Column("api_key_hint", sa.String(length=32), nullable=True),
        sa.Column("last_tested_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_test_status", sa.String(length=16), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("workspace_id", sa.Uuid(), nullable=False),
        sa.ForeignKeyConstraint(["workspace_id"], ["workspaces.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        if_not_exists=True,
    )
    create_index_if_columns_present(
        "ix_llm_integrations_created_at",
        "llm_integrations",
        ["created_at"],
        unique=False,
    )
    create_index_if_columns_present(
        "ix_llm_integrations_workspace_id",
        "llm_integrations",
        ["workspace_id"],
        unique=False,
    )

    op.create_table(
        "notification_integrations",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("name", sa.String(length=128), nullable=False),
        sa.Column("provider", sa.String(length=32), nullable=False),
        sa.Column("encrypted_webhook_url", sa.Text(), nullable=False),
        sa.Column("webhook_hint", sa.String(length=32), nullable=True),
        sa.Column("last_tested_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_test_status", sa.String(length=16), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("workspace_id", sa.Uuid(), nullable=False),
        sa.ForeignKeyConstraint(["workspace_id"], ["workspaces.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        if_not_exists=True,
    )
    create_index_if_columns_present(
        "ix_notification_integrations_created_at",
        "notification_integrations",
        ["created_at"],
        unique=False,
    )
    create_index_if_columns_present(
        "ix_notification_integrations_workspace_id",
        "notification_integrations",
        ["workspace_id"],
        unique=False,
    )

    op.create_table(
        "sandbox_profiles",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("workspace_id", sa.Uuid(), nullable=True),
        sa.Column("name", sa.String(length=128), nullable=False),
        sa.Column("generation_mode", sa.String(length=24), nullable=False),
        sa.Column("ecosystem", sa.String(length=32), nullable=False),
        sa.Column("base_image", sa.String(length=128), nullable=False),
        sa.Column("package_manager", sa.String(length=32), nullable=False),
        sa.Column("system_packages", sa.JSON(), nullable=False),
        sa.Column("language_packages", sa.JSON(), nullable=False),
        sa.Column("manifest_files", sa.JSON(), nullable=False),
        sa.Column("default_test_command", sa.String(length=255), nullable=False),
        sa.Column("memory_limit_mb", sa.Integer(), nullable=False),
        sa.Column("timeout_seconds", sa.Integer(), nullable=False),
        sa.Column("manifest_hash", sa.String(length=64), nullable=False),
        sa.Column("cached_image_tag", sa.String(length=255), nullable=True),
        sa.Column("build_status", sa.String(length=32), nullable=False),
        sa.Column("build_error", sa.Text(), nullable=True),
        sa.Column("last_built_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["workspace_id"], ["workspaces.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        if_not_exists=True,
    )
    create_index_if_columns_present(
        "ix_sandbox_profiles_created_at",
        "sandbox_profiles",
        ["created_at"],
        unique=False,
    )
    create_index_if_columns_present(
        "ix_sandbox_profiles_ecosystem",
        "sandbox_profiles",
        ["ecosystem"],
        unique=False,
    )
    create_index_if_columns_present(
        "ix_sandbox_profiles_manifest_hash",
        "sandbox_profiles",
        ["manifest_hash"],
        unique=False,
    )
    create_index_if_columns_present(
        "ix_sandbox_profiles_workspace_id",
        "sandbox_profiles",
        ["workspace_id"],
        unique=False,
    )

    op.create_table(
        "projects",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("name", sa.String(length=128), nullable=False),
        sa.Column("repo_url", sa.String(length=255), nullable=True),
        sa.Column("default_branch", sa.String(length=128), nullable=False),
        sa.Column("service_name", sa.String(length=128), nullable=True),
        sa.Column("observability_project_slug", sa.String(length=255), nullable=True),
        sa.Column("vcs_integration_id", sa.Uuid(), nullable=True),
        sa.Column("observability_integration_id", sa.Uuid(), nullable=True),
        sa.Column("llm_integration_id", sa.Uuid(), nullable=True),
        sa.Column("notification_integration_id", sa.Uuid(), nullable=True),
        sa.Column("sandbox_profile_id", sa.Uuid(), nullable=True),
        sa.Column("branch_prefix", sa.String(length=128), nullable=False),
        sa.Column("confidence_threshold", sa.Float(), nullable=False),
        sa.Column("test_command_override", sa.String(length=1024), nullable=True),
        sa.Column("auto_remediate", sa.Boolean(), nullable=False),
        sa.Column("is_active", sa.Boolean(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("workspace_id", sa.Uuid(), nullable=False),
        sa.ForeignKeyConstraint(
            ["llm_integration_id"], ["llm_integrations.id"], ondelete="SET NULL"
        ),
        sa.ForeignKeyConstraint(
            ["notification_integration_id"], ["notification_integrations.id"], ondelete="SET NULL"
        ),
        sa.ForeignKeyConstraint(
            ["observability_integration_id"], ["observability_integrations.id"], ondelete="SET NULL"
        ),
        sa.ForeignKeyConstraint(
            ["sandbox_profile_id"], ["sandbox_profiles.id"], ondelete="SET NULL"
        ),
        sa.ForeignKeyConstraint(
            ["vcs_integration_id"], ["vcs_integrations.id"], ondelete="SET NULL"
        ),
        sa.ForeignKeyConstraint(["workspace_id"], ["workspaces.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        if_not_exists=True,
    )
    create_index_if_columns_present(
        "ix_projects_created_at",
        "projects",
        ["created_at"],
        unique=False,
    )
    create_index_if_columns_present(
        "ix_projects_is_active",
        "projects",
        ["is_active"],
        unique=False,
    )
    create_index_if_columns_present(
        "ix_projects_repo_url",
        "projects",
        ["repo_url"],
        unique=True,
    )
    create_index_if_columns_present(
        "ix_projects_sandbox_profile_id",
        "projects",
        ["sandbox_profile_id"],
        unique=False,
    )
    create_index_if_columns_present(
        "ix_projects_service_name",
        "projects",
        ["service_name"],
        unique=True,
    )
    create_index_if_columns_present(
        "ix_projects_workspace_id",
        "projects",
        ["workspace_id"],
        unique=False,
    )

    op.create_table(
        "incidents",
        sa.Column("incident_id", sa.String(length=32), nullable=False),
        sa.Column("fingerprint", sa.String(length=64), nullable=False),
        sa.Column("source", sa.String(length=16), nullable=False),
        sa.Column("service_name", sa.String(length=128), nullable=False),
        sa.Column("environment", sa.String(length=32), nullable=False),
        sa.Column("exception_type", sa.String(length=256), nullable=False),
        sa.Column("error_summary", sa.Text(), nullable=False),
        sa.Column("stack_trace", sa.Text(), nullable=False),
        sa.Column("top_frames", sa.JSON(), nullable=False),
        sa.Column("trace_id", sa.String(length=64), nullable=True),
        sa.Column("repo_url", sa.String(length=512), nullable=False),
        sa.Column("base_commit", sa.String(length=64), nullable=False),
        sa.Column("scrubbed_payload", sa.JSON(), nullable=False),
        sa.Column("occurrence_count", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("failure_reason", sa.Text(), nullable=False),
        sa.Column("last_run_id", sa.String(length=32), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("last_seen_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("workspace_id", sa.Uuid(), nullable=False),
        sa.ForeignKeyConstraint(["workspace_id"], ["workspaces.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("incident_id"),
        sa.UniqueConstraint(
            "workspace_id", "fingerprint", name="uq_incidents_workspace_fingerprint"
        ),
        if_not_exists=True,
    )
    create_index_if_columns_present(
        "ix_incidents_created_at",
        "incidents",
        ["created_at"],
        unique=False,
    )
    create_index_if_columns_present(
        "ix_incidents_fingerprint",
        "incidents",
        ["fingerprint"],
        unique=False,
    )
    create_index_if_columns_present(
        "ix_incidents_workspace_id",
        "incidents",
        ["workspace_id"],
        unique=False,
    )

    op.create_table(
        "remediation_runs",
        sa.Column("run_id", sa.String(length=32), nullable=False),
        sa.Column("incident_id", sa.String(length=32), nullable=False),
        sa.Column("thread_id", sa.String(length=64), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("attempt_count", sa.Integer(), nullable=False),
        sa.Column("confidence_score", sa.Float(), nullable=False),
        sa.Column("pr_url", sa.String(length=512), nullable=True),
        sa.Column("branch_name", sa.String(length=255), nullable=True),
        sa.Column("failure_reason", sa.Text(), nullable=False),
        sa.Column("event_count", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("workspace_id", sa.Uuid(), nullable=False),
        sa.ForeignKeyConstraint(["workspace_id"], ["workspaces.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("run_id"),
        if_not_exists=True,
    )
    create_index_if_columns_present(
        "ix_remediation_runs_created_at",
        "remediation_runs",
        ["created_at"],
        unique=False,
    )
    create_index_if_columns_present(
        "ix_remediation_runs_incident_id",
        "remediation_runs",
        ["incident_id"],
        unique=False,
    )
    create_index_if_columns_present(
        "ix_remediation_runs_status",
        "remediation_runs",
        ["status"],
        unique=False,
    )
    create_index_if_columns_present(
        "ix_remediation_runs_thread_id",
        "remediation_runs",
        ["thread_id"],
        unique=True,
    )
    create_index_if_columns_present(
        "ix_remediation_runs_workspace_id",
        "remediation_runs",
        ["workspace_id"],
        unique=False,
    )

    op.create_table(
        "remediation_events",
        sa.Column("event_id", sa.String(length=32), nullable=False),
        sa.Column("run_id", sa.String(length=32), nullable=False),
        sa.Column("incident_id", sa.String(length=32), nullable=False),
        sa.Column("node", sa.String(length=64), nullable=False),
        sa.Column("event_type", sa.String(length=32), nullable=False),
        sa.Column("message", sa.Text(), nullable=False),
        sa.Column("attempt", sa.Integer(), nullable=False),
        sa.Column("duration_ms", sa.Integer(), nullable=True),
        sa.Column("data", sa.JSON(), nullable=False),
        sa.Column("timestamp", sa.DateTime(timezone=True), nullable=False),
        sa.Column("workspace_id", sa.Uuid(), nullable=False),
        sa.ForeignKeyConstraint(["workspace_id"], ["workspaces.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("event_id"),
        if_not_exists=True,
    )
    create_index_if_columns_present(
        "ix_remediation_events_incident_id",
        "remediation_events",
        ["incident_id"],
        unique=False,
    )
    create_index_if_columns_present(
        "ix_remediation_events_run_id",
        "remediation_events",
        ["run_id"],
        unique=False,
    )
    create_index_if_columns_present(
        "ix_remediation_events_timestamp",
        "remediation_events",
        ["timestamp"],
        unique=False,
    )
    create_index_if_columns_present(
        "ix_remediation_events_workspace_id",
        "remediation_events",
        ["workspace_id"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_table("remediation_events")
    op.drop_table("remediation_runs")
    op.drop_table("incidents")
    op.drop_table("projects")
    op.drop_table("sandbox_profiles")
    op.drop_table("notification_integrations")
    op.drop_table("llm_integrations")
    op.drop_table("observability_integrations")
    op.drop_table("vcs_integrations")
    op.drop_table("workspace_members")
    op.drop_table("workspaces")
    op.drop_table("users")
