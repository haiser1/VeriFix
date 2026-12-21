"""GitHub App 1-click connector: install URL, callback, and repository list."""

from __future__ import annotations

import json
import logging
import secrets
from typing import Annotated, Any
from urllib.parse import urlencode
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from fastapi.responses import RedirectResponse
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings
from app.core.auth import (
    get_current_user,
    get_current_workspace,
    require_real_workspace_pair,
)
from app.db import get_db_session
from app.integrations.github_app import GitHubAppError, GitHubAppService
from app.models import User, VcsIntegration, Workspace, WorkspaceMember

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/integrations/github", tags=["integrations"])

INSTALL_STATE_TTL_SECONDS = 600
INSTALL_STATE_PREFIX = "gh:install:"


def _settings(request: Request) -> Settings:
    settings: Settings | None = getattr(request.app.state, "settings", None)
    if settings is None:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Settings are not initialized",
        )
    return settings


def _service(request: Request) -> GitHubAppService:
    return GitHubAppService(
        settings=_settings(request),
        redis_client=request.app.state.redis,
    )


def _safe_return_to(value: str | None) -> str | None:
    if not value or not value.startswith("/") or value.startswith("//"):
        return None
    if "\\" in value or any(character in value for character in "\r\n"):
        return None
    return value


@router.get("/install-url")
async def github_install_url(
    request: Request,
    user: Annotated[User, Depends(get_current_user)],
    workspace_pair: Annotated[
        tuple[Workspace, WorkspaceMember], Depends(require_real_workspace_pair)
    ],
    return_to: Annotated[str | None, Query(max_length=512)] = None,
) -> dict[str, Any]:
    """Return the GitHub App install URL bound to the active workspace."""
    settings = _settings(request)
    workspace, _ = workspace_pair
    state = secrets.token_urlsafe(32)
    safe_return_to = _safe_return_to(return_to)
    await request.app.state.redis.set(
        f"{INSTALL_STATE_PREFIX}{state}",
        json.dumps(
            {
                "user_id": str(user.id),
                "workspace_id": str(workspace.id),
                **({"return_to": safe_return_to} if safe_return_to else {}),
            }
        ),
        ex=INSTALL_STATE_TTL_SECONDS,
    )
    query = urlencode({"state": state})
    return {
        "install_url": (
            f"https://github.com/apps/{settings.github_app_slug}/installations/new?{query}"
        ),
        "state": state,
    }


@router.get("/callback")
async def github_install_callback(
    request: Request,
    installation_id: Annotated[int, Query(alias="installation_id")],
    state: Annotated[str, Query(min_length=1)],
    user: Annotated[User, Depends(get_current_user)],
    session: Annotated[AsyncSession, Depends(get_db_session)],
) -> RedirectResponse:
    """Store the installed GitHub App as the workspace's VCS integration."""
    settings = _settings(request)
    redis = request.app.state.redis
    raw = await redis.get(f"{INSTALL_STATE_PREFIX}{state}")
    if raw is None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid or expired installation state",
        )
    await redis.delete(f"{INSTALL_STATE_PREFIX}{state}")
    try:
        payload = json.loads(raw)
    except (TypeError, ValueError) as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid installation state payload",
        ) from exc
    raw_workspace_id = payload.get("workspace_id")
    if not raw_workspace_id:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Installation state has no workspace",
        )
    try:
        workspace_id = UUID(str(raw_workspace_id))
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Installation state has invalid workspace",
        ) from exc
    # The state was minted for one user; only that user may complete it.
    if payload.get("user_id") != str(user.id):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Installation state belongs to another user",
        )
    member = await session.scalar(
        select(WorkspaceMember).where(
            WorkspaceMember.workspace_id == workspace_id,
            WorkspaceMember.user_id == user.id,
        )
    )
    if member is None:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Not a member of this workspace",
        )

    service = _service(request)
    try:
        installation = await service.get_installation(installation_id)
    except GitHubAppError as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=str(exc),
        ) from exc
    finally:
        await service.aclose()

    account = installation.get("account") if isinstance(installation, dict) else {}
    account = account if isinstance(account, dict) else {}
    account_login = account.get("login")
    account_type = account.get("type")

    record = await session.scalar(
        select(VcsIntegration).where(VcsIntegration.installation_id == installation_id)
    )
    if record is None:
        record = VcsIntegration(
            workspace_id=workspace_id,
            name=f"GitHub App ({account_login or installation_id})",
            provider="github",
            api_url="https://api.github.com",
            auth_mode="github_app",
            installation_id=installation_id,
            account_login=account_login,
            account_type=account_type,
        )
        session.add(record)
    elif record.workspace_id != workspace_id:
        # The installation already belongs to another workspace; moving it
        # would silently hand the tenant's connector to someone else.
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="This GitHub installation is already connected to another workspace",
        )
    else:
        record.auth_mode = "github_app"
        record.account_login = account_login
        record.account_type = account_type
    await session.commit()

    return_to = _safe_return_to(payload.get("return_to"))
    destination = return_to or "/manage?tab=integrations&github=connected"
    return RedirectResponse(
        url=f"{settings.frontend_url.rstrip('/')}{destination}",
        status_code=status.HTTP_302_FOUND,
    )


@router.get("/{integration_id}/repositories")
async def list_github_repositories(
    integration_id: UUID,
    request: Request,
    workspace_pair: Annotated[
        tuple[Workspace, WorkspaceMember], Depends(get_current_workspace)
    ],
    session: Annotated[AsyncSession, Depends(get_db_session)],
) -> list[dict[str, Any]]:
    """List the repositories the workspace's GitHub App installation can access."""
    workspace, _ = workspace_pair
    record = await session.scalar(
        select(VcsIntegration).where(
            VcsIntegration.id == integration_id,
            VcsIntegration.workspace_id == workspace.id,
        )
    )
    if record is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="GitHub integration not found",
        )
    if record.installation_id is None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="GitHub integration has no installation",
        )

    service = _service(request)
    try:
        return await service.list_installation_repositories(record.installation_id)
    except GitHubAppError as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=str(exc),
        ) from exc
    finally:
        await service.aclose()
