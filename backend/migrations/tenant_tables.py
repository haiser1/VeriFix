"""Typed table definitions used by the VeriFix Alembic revisions.

The revisions write rows with plain SQL, so the column types are declared
here. That matters for UUID columns: SQLAlchemy stores a ``Uuid`` as a 32
character hex string on SQLite and as a native ``uuid`` on PostgreSQL, and the
application reads those columns through the ORM. Writing a dashed UUID string
by hand would store a value the ORM cannot decode.
"""

from __future__ import annotations

import sqlalchemy as sa

users = sa.table(
    "users",
    sa.column("id", sa.Uuid()),
    sa.column("github_user_id", sa.BigInteger()),
    sa.column("github_username", sa.String()),
    sa.column("email", sa.String()),
    sa.column("avatar_url", sa.String()),
    sa.column("created_at", sa.DateTime(timezone=True)),
    sa.column("updated_at", sa.DateTime(timezone=True)),
)

workspaces = sa.table(
    "workspaces",
    sa.column("id", sa.Uuid()),
    sa.column("name", sa.String()),
    sa.column("slug", sa.String()),
    sa.column("plan_tier", sa.String()),
    sa.column("owner_id", sa.Uuid()),
    sa.column("created_at", sa.DateTime(timezone=True)),
    sa.column("updated_at", sa.DateTime(timezone=True)),
)

workspace_members = sa.table(
    "workspace_members",
    sa.column("id", sa.Uuid()),
    sa.column("workspace_id", sa.Uuid()),
    sa.column("user_id", sa.Uuid()),
    sa.column("role", sa.String()),
    sa.column("joined_at", sa.DateTime(timezone=True)),
)

vcs_integrations = sa.table(
    "vcs_integrations",
    sa.column("id", sa.Uuid()),
    sa.column("workspace_id", sa.Uuid()),
    sa.column("name", sa.String()),
    sa.column("provider", sa.String()),
    sa.column("api_url", sa.String()),
    sa.column("auth_mode", sa.String()),
    sa.column("encrypted_token", sa.Text()),
    sa.column("token_hint", sa.String()),
    sa.column("created_at", sa.DateTime(timezone=True)),
    sa.column("updated_at", sa.DateTime(timezone=True)),
)

observability_integrations = sa.table(
    "observability_integrations",
    sa.column("id", sa.Uuid()),
    sa.column("workspace_id", sa.Uuid()),
    sa.column("name", sa.String()),
    sa.column("provider", sa.String()),
    sa.column("api_url", sa.String()),
    sa.column("auth_mode", sa.String()),
    sa.column("encrypted_api_token", sa.Text()),
    sa.column("token_hint", sa.String()),
    sa.column("encrypted_webhook_secret", sa.Text()),
    sa.column("created_at", sa.DateTime(timezone=True)),
    sa.column("updated_at", sa.DateTime(timezone=True)),
)

llm_integrations = sa.table(
    "llm_integrations",
    sa.column("id", sa.Uuid()),
    sa.column("workspace_id", sa.Uuid()),
    sa.column("name", sa.String()),
    sa.column("provider", sa.String()),
    sa.column("fast_model", sa.String()),
    sa.column("reasoning_model", sa.String()),
    sa.column("encrypted_api_key", sa.Text()),
    sa.column("api_key_hint", sa.String()),
    sa.column("created_at", sa.DateTime(timezone=True)),
    sa.column("updated_at", sa.DateTime(timezone=True)),
)

projects = sa.table(
    "projects",
    sa.column("id", sa.Uuid()),
    sa.column("workspace_id", sa.Uuid()),
    sa.column("name", sa.String()),
    sa.column("repo_url", sa.String()),
    sa.column("default_branch", sa.String()),
    sa.column("service_name", sa.String()),
    sa.column("observability_project_slug", sa.String()),
    sa.column("branch_prefix", sa.String()),
    sa.column("confidence_threshold", sa.Float()),
    sa.column("test_command_override", sa.String()),
    sa.column("auto_remediate", sa.Boolean()),
    sa.column("is_active", sa.Boolean()),
    sa.column("created_at", sa.DateTime(timezone=True)),
    sa.column("updated_at", sa.DateTime(timezone=True)),
    sa.column("vcs_integration_id", sa.Uuid()),
    sa.column("observability_integration_id", sa.Uuid()),
    sa.column("llm_integration_id", sa.Uuid()),
    sa.column("notification_integration_id", sa.Uuid()),
)
