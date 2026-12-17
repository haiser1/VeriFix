# ruff: noqa: E501 - generated file, the column definitions read better on one line
"""Column definitions for every table the application owns.

Revision 0002 uses this to bring a database created by an earlier release
up to the current schema: any column that is missing is added. The
definitions are a static snapshot, so an old revision keeps behaving the
same way after the models change.

``workspace_id`` is deliberately left out: its type depends on the dialect
and legacy rows have to be backfilled before it can become mandatory.
"""

from __future__ import annotations

from typing import Any

import sqlalchemy as sa

TABLE_COLUMNS: dict[str, list[sa.Column[Any]]] = {
    "incidents": [
        sa.Column("fingerprint", sa.String(64), nullable=False, server_default=sa.text("''")),
        sa.Column("source", sa.String(16), nullable=False, server_default=sa.text("''")),
        sa.Column(
            "service_name", sa.String(128), nullable=False, server_default=sa.text("'unknown'")
        ),
        sa.Column(
            "environment", sa.String(32), nullable=False, server_default=sa.text("'unknown'")
        ),
        sa.Column("exception_type", sa.String(256), nullable=False, server_default=sa.text("''")),
        sa.Column("error_summary", sa.Text, nullable=False, server_default=sa.text("''")),
        sa.Column("stack_trace", sa.Text, nullable=False, server_default=sa.text("''")),
        sa.Column("top_frames", sa.JSON, nullable=False, server_default=sa.text("'{}'")),
        sa.Column("trace_id", sa.String(64), nullable=True),
        sa.Column("repo_url", sa.String(512), nullable=False, server_default=sa.text("''")),
        sa.Column("base_commit", sa.String(64), nullable=False, server_default=sa.text("'HEAD'")),
        sa.Column("scrubbed_payload", sa.JSON, nullable=False, server_default=sa.text("'{}'")),
        sa.Column("occurrence_count", sa.Integer, nullable=False, server_default=sa.text("'1'")),
        sa.Column("status", sa.String(32), nullable=False, server_default=sa.text("'triaging'")),
        sa.Column("failure_reason", sa.Text, nullable=False, server_default=sa.text("''")),
        sa.Column("last_run_id", sa.String(32), nullable=True),
        sa.Column("created_at", sa.DateTime, nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime, nullable=False, server_default=sa.func.now()),
        sa.Column("last_seen_at", sa.DateTime, nullable=False, server_default=sa.func.now()),
    ],
    "llm_integrations": [
        sa.Column("name", sa.String(128), nullable=False, server_default=sa.text("''")),
        sa.Column("provider", sa.String(32), nullable=False, server_default=sa.text("''")),
        sa.Column("base_url", sa.String(512), nullable=True),
        sa.Column("fast_model", sa.String(128), nullable=False, server_default=sa.text("''")),
        sa.Column("reasoning_model", sa.String(128), nullable=False, server_default=sa.text("''")),
        sa.Column("encrypted_api_key", sa.Text, nullable=True),
        sa.Column("api_key_hint", sa.String(32), nullable=True),
        sa.Column("last_tested_at", sa.DateTime, nullable=True),
        sa.Column("last_test_status", sa.String(16), nullable=True),
        sa.Column("created_at", sa.DateTime, nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime, nullable=False, server_default=sa.func.now()),
    ],
    "notification_integrations": [
        sa.Column("name", sa.String(128), nullable=False, server_default=sa.text("''")),
        sa.Column("provider", sa.String(32), nullable=False, server_default=sa.text("'slack'")),
        sa.Column("encrypted_webhook_url", sa.Text, nullable=False, server_default=sa.text("''")),
        sa.Column("webhook_hint", sa.String(32), nullable=True),
        sa.Column("last_tested_at", sa.DateTime, nullable=True),
        sa.Column("last_test_status", sa.String(16), nullable=True),
        sa.Column("created_at", sa.DateTime, nullable=False, server_default=sa.func.now()),
    ],
    "observability_integrations": [
        sa.Column("name", sa.String(128), nullable=False, server_default=sa.text("''")),
        sa.Column("provider", sa.String(32), nullable=False, server_default=sa.text("'sentry'")),
        sa.Column("api_url", sa.String(512), nullable=True),
        sa.Column("logs_url", sa.String(512), nullable=True),
        sa.Column("org_slug", sa.String(128), nullable=True),
        sa.Column(
            "auth_mode", sa.String(24), nullable=False, server_default=sa.text("'sentry_app'")
        ),
        sa.Column("installation_uuid", sa.String(64), nullable=True),
        sa.Column("encrypted_refresh_token", sa.Text, nullable=True),
        sa.Column("token_expires_at", sa.DateTime, nullable=True),
        sa.Column("encrypted_api_token", sa.Text, nullable=True),
        sa.Column("token_hint", sa.String(32), nullable=True),
        sa.Column("encrypted_webhook_secret", sa.Text, nullable=True),
        sa.Column("last_tested_at", sa.DateTime, nullable=True),
        sa.Column("last_test_status", sa.String(16), nullable=True),
        sa.Column("created_at", sa.DateTime, nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime, nullable=False, server_default=sa.func.now()),
    ],
    "projects": [
        sa.Column("name", sa.String(128), nullable=False, server_default=sa.text("''")),
        sa.Column("repo_url", sa.String(255), nullable=True),
        sa.Column(
            "default_branch", sa.String(128), nullable=False, server_default=sa.text("'main'")
        ),
        sa.Column("service_name", sa.String(128), nullable=True),
        sa.Column("observability_project_slug", sa.String(255), nullable=True),
        sa.Column("vcs_integration_id", sa.Uuid, nullable=True),
        sa.Column("observability_integration_id", sa.Uuid, nullable=True),
        sa.Column("llm_integration_id", sa.Uuid, nullable=True),
        sa.Column("notification_integration_id", sa.Uuid, nullable=True),
        sa.Column("sandbox_profile_id", sa.Uuid, nullable=True),
        sa.Column(
            "branch_prefix",
            sa.String(128),
            nullable=False,
            server_default=sa.text("'fix/verifix-'"),
        ),
        sa.Column(
            "confidence_threshold", sa.Float, nullable=False, server_default=sa.text("'0.85'")
        ),
        sa.Column("test_command_override", sa.String(1024), nullable=True),
        sa.Column("auto_remediate", sa.Boolean, nullable=False, server_default=sa.true()),
        sa.Column("is_active", sa.Boolean, nullable=False, server_default=sa.true()),
        sa.Column("created_at", sa.DateTime, nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime, nullable=False, server_default=sa.func.now()),
    ],
    "remediation_events": [
        sa.Column("run_id", sa.String(32), nullable=False, server_default=sa.text("''")),
        sa.Column("incident_id", sa.String(32), nullable=False, server_default=sa.text("''")),
        sa.Column("node", sa.String(64), nullable=False, server_default=sa.text("''")),
        sa.Column("event_type", sa.String(32), nullable=False, server_default=sa.text("''")),
        sa.Column("message", sa.Text, nullable=False, server_default=sa.text("''")),
        sa.Column("attempt", sa.Integer, nullable=False, server_default=sa.text("'0'")),
        sa.Column("duration_ms", sa.Integer, nullable=True),
        sa.Column("data", sa.JSON, nullable=False, server_default=sa.text("'{}'")),
        sa.Column("timestamp", sa.DateTime, nullable=False, server_default=sa.func.now()),
    ],
    "remediation_runs": [
        sa.Column("incident_id", sa.String(32), nullable=False, server_default=sa.text("''")),
        sa.Column("thread_id", sa.String(64), nullable=False, server_default=sa.text("''")),
        sa.Column("status", sa.String(32), nullable=False, server_default=sa.text("'queued'")),
        sa.Column("attempt_count", sa.Integer, nullable=False, server_default=sa.text("'0'")),
        sa.Column("confidence_score", sa.Float, nullable=False, server_default=sa.text("'0.0'")),
        sa.Column("pr_url", sa.String(512), nullable=True),
        sa.Column("branch_name", sa.String(255), nullable=True),
        sa.Column("failure_reason", sa.Text, nullable=False, server_default=sa.text("''")),
        sa.Column("event_count", sa.Integer, nullable=False, server_default=sa.text("'0'")),
        sa.Column("created_at", sa.DateTime, nullable=False, server_default=sa.func.now()),
        sa.Column("started_at", sa.DateTime, nullable=True),
        sa.Column("finished_at", sa.DateTime, nullable=True),
        sa.Column("updated_at", sa.DateTime, nullable=False, server_default=sa.func.now()),
    ],
    "sandbox_profiles": [
        sa.Column("name", sa.String(128), nullable=False, server_default=sa.text("''")),
        sa.Column(
            "generation_mode", sa.String(24), nullable=False, server_default=sa.text("'auto_repo'")
        ),
        sa.Column("ecosystem", sa.String(32), nullable=False, server_default=sa.text("''")),
        sa.Column("base_image", sa.String(128), nullable=False, server_default=sa.text("''")),
        sa.Column(
            "package_manager", sa.String(32), nullable=False, server_default=sa.text("'pip'")
        ),
        sa.Column("system_packages", sa.JSON, nullable=False, server_default=sa.text("'{}'")),
        sa.Column("language_packages", sa.JSON, nullable=False, server_default=sa.text("'{}'")),
        sa.Column("manifest_files", sa.JSON, nullable=False, server_default=sa.text("'{}'")),
        sa.Column(
            "default_test_command", sa.String(255), nullable=False, server_default=sa.text("''")
        ),
        sa.Column("memory_limit_mb", sa.Integer, nullable=False, server_default=sa.text("'512'")),
        sa.Column("timeout_seconds", sa.Integer, nullable=False, server_default=sa.text("'30'")),
        sa.Column("manifest_hash", sa.String(64), nullable=False, server_default=sa.text("''")),
        sa.Column("cached_image_tag", sa.String(255), nullable=True),
        sa.Column(
            "build_status", sa.String(32), nullable=False, server_default=sa.text("'pending'")
        ),
        sa.Column("build_error", sa.Text, nullable=True),
        sa.Column("last_built_at", sa.DateTime, nullable=True),
        sa.Column("created_at", sa.DateTime, nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime, nullable=False, server_default=sa.func.now()),
    ],
    "users": [
        sa.Column("github_user_id", sa.BigInteger, nullable=False, server_default=sa.text("'0'")),
        sa.Column("github_username", sa.String(64), nullable=False, server_default=sa.text("''")),
        sa.Column("email", sa.String(255), nullable=True),
        sa.Column("avatar_url", sa.String(512), nullable=True),
        sa.Column("created_at", sa.DateTime, nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime, nullable=False, server_default=sa.func.now()),
    ],
    "vcs_integrations": [
        sa.Column("name", sa.String(128), nullable=False, server_default=sa.text("''")),
        sa.Column("provider", sa.String(32), nullable=False, server_default=sa.text("'github'")),
        sa.Column(
            "api_url",
            sa.String(512),
            nullable=False,
            server_default=sa.text("'https://api.github.com'"),
        ),
        sa.Column(
            "auth_mode", sa.String(24), nullable=False, server_default=sa.text("'github_app'")
        ),
        sa.Column("installation_id", sa.BigInteger, nullable=True),
        sa.Column("account_login", sa.String(128), nullable=True),
        sa.Column("account_type", sa.String(32), nullable=True),
        sa.Column("encrypted_token", sa.Text, nullable=True),
        sa.Column("token_hint", sa.String(32), nullable=True),
        sa.Column("last_tested_at", sa.DateTime, nullable=True),
        sa.Column("last_test_status", sa.String(16), nullable=True),
        sa.Column("created_at", sa.DateTime, nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime, nullable=False, server_default=sa.func.now()),
    ],
    "workspace_members": [
        sa.Column("role", sa.String(24), nullable=False, server_default=sa.text("'owner'")),
        sa.Column("joined_at", sa.DateTime, nullable=False, server_default=sa.func.now()),
    ],
    "workspaces": [
        sa.Column("name", sa.String(128), nullable=False, server_default=sa.text("''")),
        sa.Column("slug", sa.String(128), nullable=False, server_default=sa.text("''")),
        sa.Column("plan_tier", sa.String(32), nullable=False, server_default=sa.text("'free'")),
        sa.Column("created_at", sa.DateTime, nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime, nullable=False, server_default=sa.func.now()),
    ],
}
