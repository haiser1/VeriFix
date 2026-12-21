"""Add the demo workspace flag and the local pull-request preview columns.

Revision ID: 0004_demo_workspace
Revises: 0003_legacy_integration_data
Create Date: 2026-12-17

``workspaces.is_demo`` and ``projects.is_demo`` mark the seeded, read-only
demo tenant. ``remediation_runs`` gains the PR metadata a simulated preview
needs (``pr_mode``, ``pr_title``, ``pr_body``, ``is_draft``); existing rows are
backfilled to ``pr_mode = 'real'`` because they were opened on GitHub.

A partial unique index keeps one demo workspace per owner on PostgreSQL. Every
step is skipped when the target database already has it, so the revision is
safe to run on a fresh install.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

from migrations.helpers import (
    add_column_if_missing,
    column_names,
    index_exists,
    table_exists,
)

revision: str = "0004_demo_workspace"
down_revision: str | None = "0003_legacy_integration_data"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

DEMO_INDEX_NAME = "uq_workspaces_owner_demo"


def upgrade() -> None:
    _add_demo_flags()
    _add_pull_request_preview_columns()
    _enforce_one_demo_workspace_per_owner()


def _add_demo_flags() -> None:
    """Add the demo flags, defaulting every existing row to a real tenant."""
    for table in ("workspaces", "projects"):
        add_column_if_missing(
            table,
            sa.Column("is_demo", sa.Boolean(), nullable=False, server_default=sa.false()),
        )


def _add_pull_request_preview_columns() -> None:
    """Add the local PR preview metadata to the remediation runs."""
    add_column_if_missing(
        "remediation_runs",
        sa.Column(
            "pr_mode", sa.String(length=16), nullable=False, server_default=sa.text("'real'")
        ),
    )
    add_column_if_missing(
        "remediation_runs", sa.Column("pr_title", sa.String(length=255), nullable=True)
    )
    add_column_if_missing("remediation_runs", sa.Column("pr_body", sa.Text(), nullable=True))
    add_column_if_missing(
        "remediation_runs",
        sa.Column("is_draft", sa.Boolean(), nullable=False, server_default=sa.false()),
    )
    if table_exists("remediation_runs") and "pr_mode" in column_names("remediation_runs"):
        # Rows written before this revision describe real GitHub pull requests.
        op.execute("UPDATE remediation_runs SET pr_mode = 'real' WHERE pr_mode IS NULL")


def _enforce_one_demo_workspace_per_owner() -> None:
    """One demo workspace per owner.

    PostgreSQL gets a partial unique index. SQLite cannot index a filtered
    predicate the same way, so the endpoint's membership lookup plus the
    ``IntegrityError`` fallback keeps it idempotent there.
    """
    if not table_exists("workspaces"):
        return
    if not {"owner_id", "is_demo"} <= column_names("workspaces"):
        return
    if index_exists(DEMO_INDEX_NAME):
        return
    if op.get_bind().dialect.name != "postgresql":
        return
    op.execute(
        f"CREATE UNIQUE INDEX {DEMO_INDEX_NAME} ON workspaces (owner_id) WHERE is_demo = true"
    )


def downgrade() -> None:
    """Drop what this revision added; the demo rows stay and become real ones."""
    if index_exists(DEMO_INDEX_NAME):
        op.execute(f"DROP INDEX {DEMO_INDEX_NAME}")
    for table, columns in (
        ("remediation_runs", ("pr_mode", "pr_title", "pr_body", "is_draft")),
        ("projects", ("is_demo",)),
        ("workspaces", ("is_demo",)),
    ):
        if not table_exists(table):
            continue
        present = column_names(table)
        for column in columns:
            if column in present:
                op.drop_column(table, column)
