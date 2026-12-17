"""Copy legacy ``project_integrations`` rows into the hub/spoke schema.

Revision ID: 0003_legacy_integration_data
Revises: 0002_legacy_schema_upgrades
Create Date: 2026-12-17

Older deployments stored every integration in one ``project_integrations`` table.
Each row is copied into a ``projects`` hub row plus the matching spoke rows,
preserving the existing Fernet ciphertext. The legacy table is left intact.
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Any

import sqlalchemy as sa
from alembic import op

from app.core.security import (
    SecretDecryptionError,
    decrypt_secret,
    make_secret_hint,
)
from migrations.tenant_tables import (
    llm_integrations,
    observability_integrations,
    projects,
    vcs_integrations,
)

revision: str = "0003_legacy_integration_data"
down_revision: str | None = "0002_legacy_schema_upgrades"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

LEGACY_TABLE = "project_integrations"
DEFAULT_WORKSPACE_ID = uuid.UUID("00000000-0000-0000-0000-000000000002")


def upgrade() -> None:
    _migrate_legacy_integrations()


def _migrate_legacy_integrations() -> int:
    connection = op.get_bind()
    inspector = sa.inspect(connection)
    if not inspector.has_table(LEGACY_TABLE):
        return 0

    legacy = sa.Table(LEGACY_TABLE, sa.MetaData(), autoload_with=connection)
    rows = connection.execute(sa.select(legacy)).mappings().all()
    if not rows:
        return 0

    migrated = 0
    for row in rows:
        repo_url = _as_text(row.get("repo_url"))
        if not repo_url:
            continue
        existing = connection.execute(
            sa.select(projects.c.id).where(projects.c.repo_url == repo_url).limit(1)
        ).first()
        if existing is not None:
            continue

        now = datetime.now(UTC)
        project_id = uuid.uuid4()
        name = _as_text(row.get("name")) or repo_url
        links: dict[str, Any] = {
            "vcs_integration_id": None,
            "observability_integration_id": None,
            "llm_integration_id": None,
            "notification_integration_id": None,
        }

        github_token = _as_text(row.get("encrypted_github_token"))
        if github_token:
            integration_id = uuid.uuid4()
            connection.execute(
                vcs_integrations.insert().values(
                    id=integration_id,
                    workspace_id=DEFAULT_WORKSPACE_ID,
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
            integration_id = uuid.uuid4()
            connection.execute(
                observability_integrations.insert().values(
                    id=integration_id,
                    workspace_id=DEFAULT_WORKSPACE_ID,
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
            integration_id = uuid.uuid4()
            connection.execute(
                llm_integrations.insert().values(
                    id=integration_id,
                    workspace_id=DEFAULT_WORKSPACE_ID,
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
            projects.insert().values(
                id=project_id,
                workspace_id=DEFAULT_WORKSPACE_ID,
                name=name,
                repo_url=repo_url,
                default_branch=_as_text(row.get("default_branch")) or "main",
                service_name=None,
                observability_project_slug=None,
                branch_prefix="fix/verifix-",
                confidence_threshold=0.85,
                test_command_override=None,
                auto_remediate=True,
                is_active=bool(row.get("is_active", True)),
                created_at=now,
                updated_at=now,
                **links,
            )
        )
        migrated += 1

    return migrated


def _as_text(value: Any) -> str | None:
    if value is None:
        return None
    text_value = str(value).strip()
    return text_value or None


def _secret_hint(ciphertext: str | None, field: str) -> str | None:
    if not ciphertext:
        return None
    try:
        hint = make_secret_hint(decrypt_secret(ciphertext))
    except SecretDecryptionError:
        return None
    return hint or None


def downgrade() -> None:
    """Copied rows stay; the legacy table is the source of truth for rollback."""
