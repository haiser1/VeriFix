"""Scope project repo_url and service_name uniqueness to the workspace.

Revision ID: 0005_project_unique_scope
Revises: 0004_demo_workspace
Create Date: 2026-12-20

``ix_projects_service_name`` and ``ix_projects_repo_url`` were globally unique,
so a second tenant could never register its own ``orders-api`` project (and the
seeded demo workspace failed on the second user). Replace them with composite
unique indexes scoped to ``workspace_id``.
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

from migrations.helpers import column_names, index_exists, table_exists

revision: str = "0005_project_unique_scope"
down_revision: str | None = "0004_demo_workspace"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

OLD_INDEXES = ("ix_projects_service_name", "ix_projects_repo_url")
NEW_INDEXES = (
    ("uq_projects_workspace_service_name", "service_name"),
    ("uq_projects_workspace_repo_url", "repo_url"),
)


def upgrade() -> None:
    if not table_exists("projects"):
        return
    present = column_names("projects")
    if "workspace_id" not in present:
        return
    for name in OLD_INDEXES:
        if index_exists(name):
            op.drop_index(name, table_name="projects")
    for name, column in NEW_INDEXES:
        if index_exists(name) or column not in present:
            continue
        op.create_index(name, "projects", ["workspace_id", column], unique=True)


def downgrade() -> None:
    if not table_exists("projects"):
        return
    for name, _ in NEW_INDEXES:
        if index_exists(name):
            op.drop_index(name, table_name="projects")
    present = column_names("projects")
    for name, column in (
        ("ix_projects_service_name", "service_name"),
        ("ix_projects_repo_url", "repo_url"),
    ):
        if index_exists(name) or column not in present:
            continue
        op.create_index(name, "projects", [column], unique=True)
