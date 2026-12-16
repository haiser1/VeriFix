"""Tenant context: the workspace a request runs in and how rows are scoped.

VeriFix runs in two modes:

* **Multi-tenant** - people signed in with GitHub. Every tenant-owned table
  carries ``workspace_id`` and each query is filtered by the caller's
  workspace, so one tenant never sees another tenant's rows.
* **Single-tenant (self-hosted)** - nobody signed in with GitHub yet. The
  deployment owns a default workspace that holds every row, so the dashboard
  and the demo flow keep working without a login. The mode flips to
  multi-tenant automatically as soon as the first GitHub user appears.
"""

from __future__ import annotations

import logging
import uuid
from dataclasses import dataclass
from typing import Any

from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import User, Workspace, WorkspaceMember
from app.models.tenant import (
    DEFAULT_WORKSPACE_ID,
    DEFAULT_WORKSPACE_NAME,
    DEFAULT_WORKSPACE_SLUG,
    SYSTEM_GITHUB_USER_ID,
    SYSTEM_USER_ID,
)

logger = logging.getLogger(__name__)

__all__ = [
    "DEFAULT_WORKSPACE_ID",
    "DEFAULT_WORKSPACE_NAME",
    "DEFAULT_WORKSPACE_SLUG",
    "SYSTEM_GITHUB_USER_ID",
    "SYSTEM_USER_ID",
    "TenantContext",
    "ensure_system_tenant",
    "is_multi_tenant",
    "scope_to_workspace",
]


@dataclass(frozen=True)
class TenantContext:
    """The active tenant plus the membership that grants access to it."""

    workspace: Workspace
    member: WorkspaceMember
    user: User
    single_tenant: bool

    @property
    def workspace_id(self) -> uuid.UUID:
        return self.workspace.id

    @property
    def role(self) -> str:
        return self.member.role


def scope_to_workspace(column: Any, tenant: TenantContext) -> Any:
    """Filter a tenant-owned column to the active workspace.

    Rows written before the workspace existed have no ``workspace_id``. In a
    single-tenant deployment those legacy rows belong to the caller, so they
    stay visible; in a multi-tenant deployment they belong to nobody and are
    hidden.
    """
    if tenant.single_tenant:
        return or_(column == tenant.workspace_id, column.is_(None))
    return column == tenant.workspace_id


async def is_multi_tenant(db: AsyncSession) -> bool:
    """True once at least one real GitHub user has signed in."""
    count = await db.scalar(
        select(func.count()).select_from(User).where(User.github_user_id != SYSTEM_GITHUB_USER_ID)
    )
    return int(count or 0) > 0


async def ensure_system_tenant(db: AsyncSession) -> tuple[User, Workspace]:
    """Create the self-hosted system owner and its default workspace if absent."""
    user = await db.get(User, SYSTEM_USER_ID)
    if user is None:
        user = User(
            id=SYSTEM_USER_ID,
            github_user_id=SYSTEM_GITHUB_USER_ID,
            github_username="self-hosted",
        )
        db.add(user)
        await db.flush()

    workspace = await db.get(Workspace, DEFAULT_WORKSPACE_ID)
    if workspace is None:
        workspace = Workspace(
            id=DEFAULT_WORKSPACE_ID,
            name=DEFAULT_WORKSPACE_NAME,
            slug=DEFAULT_WORKSPACE_SLUG,
            plan_tier="free",
            owner_id=SYSTEM_USER_ID,
        )
        db.add(workspace)
        await db.flush()

    membership = await db.scalar(
        select(WorkspaceMember).where(
            WorkspaceMember.workspace_id == DEFAULT_WORKSPACE_ID,
            WorkspaceMember.user_id == SYSTEM_USER_ID,
        )
    )
    if membership is None:
        membership = WorkspaceMember(
            workspace_id=DEFAULT_WORKSPACE_ID,
            user_id=SYSTEM_USER_ID,
            role="owner",
        )
        db.add(membership)
    await db.commit()
    await db.refresh(user)
    await db.refresh(workspace)
    return user, workspace
