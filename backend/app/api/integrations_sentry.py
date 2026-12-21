"""Sentry Public Integration 1-click connector: install URL, callback, projects."""

from __future__ import annotations

import json
import logging
import secrets
from datetime import datetime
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
    resolve_session_workspace,
)
from app.core.security import encrypt_secret, make_secret_hint
from app.db import get_db_session
from app.integrations.sentry_app import (
    SentryAppError,
    SentryAppService,
)
from app.integrations.sentry_app import (
    parse_expires_at as _parse_sentry_expires_at,
)
from app.models import (
    ObservabilityIntegration,
    Project,
    User,
    Workspace,
    WorkspaceMember,
)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/integrations/sentry", tags=["integrations"])

INSTALL_STATE_TTL_SECONDS = 600
INSTALL_STATE_PREFIX = "sentry:install:"


def _settings(request: Request) -> Settings:
    settings: Settings | None = getattr(request.app.state, "settings", None)
    if settings is None:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Settings are not initialized",
        )
    return settings


def _safe_return_to(value: Any) -> str | None:
    if not isinstance(value, str) or not value.startswith("/") or value.startswith("//"):
        return None
    if "\\" in value or any(character in value for character in "\r\n"):
        return None
    return value


@router.get("/install-url")
async def sentry_install_url(
    request: Request,
    user: Annotated[User, Depends(get_current_user)],
    workspace_pair: Annotated[
        tuple[Workspace, WorkspaceMember], Depends(require_real_workspace_pair)
    ],
    return_to: Annotated[str | None, Query(max_length=512)] = None,
) -> dict[str, Any]:
    """Return the Sentry Public Integration install URL bound to this workspace."""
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
            f"https://sentry.io/sentry-apps/{settings.sentry_app_slug}"
            f"/external-install/?{query}"
        ),
        "state": state,
    }


async def _resolve_callback_workspace(
    request: Request,
    session: AsyncSession,
    state: str | None,
) -> tuple[UUID, str | None]:
    if not state:
        workspace, _ = await resolve_session_workspace(request, session)
        return workspace.id, None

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
        workspace_id = UUID(str(payload["workspace_id"]))
        user_id = UUID(str(payload["user_id"]))
    except (KeyError, TypeError, ValueError) as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid installation state payload",
        ) from exc

    member = await session.scalar(
        select(WorkspaceMember).where(
            WorkspaceMember.workspace_id == workspace_id,
            WorkspaceMember.user_id == user_id,
        )
    )
    if member is None:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Not a member of this workspace",
        )
    return workspace_id, _safe_return_to(payload.get("return_to"))


@router.get("/callback")
async def sentry_install_callback(
    request: Request,
    code: Annotated[str, Query(min_length=1)],
    installation_id: Annotated[str, Query(alias="installationId", min_length=1)],
    org_slug: Annotated[str, Query(alias="orgSlug", min_length=1)],
    session: Annotated[AsyncSession, Depends(get_db_session)],
    state: Annotated[str | None, Query(max_length=256)] = None,
) -> RedirectResponse:
    """Store the installed Sentry app as the workspace's observability integration."""
    settings = _settings(request)
    workspace_id, return_to = await _resolve_callback_workspace(
        request, session, state
    )

    service = SentryAppService(settings=settings)
    try:
        payload = await service.exchange_authorization_code(installation_id, code)
    except SentryAppError as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=str(exc),
        ) from exc
    finally:
        await service.aclose()

    access_token = str(payload.get("token") or payload.get("access_token") or "")
    refresh_token = str(
        payload.get("refreshToken") or payload.get("refresh_token") or ""
    )
    if not access_token:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="Sentry returned no access token",
        )

    record = await session.scalar(
        select(ObservabilityIntegration).where(
            ObservabilityIntegration.installation_uuid == installation_id
        )
    )
    if record is None:
        record = ObservabilityIntegration(
            workspace_id=workspace_id,
            name=f"Sentry ({org_slug})",
            provider="sentry",
            api_url="https://sentry.io/api/0",
            auth_mode="sentry_app",
            installation_uuid=installation_id,
            org_slug=org_slug,
        )
        session.add(record)
    elif record.workspace_id != workspace_id:
        # The installation already belongs to another workspace; moving it
        # would silently hand the tenant's connector to someone else.
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="This Sentry installation is already connected to another workspace",
        )
    else:
        record.auth_mode = "sentry_app"
        record.org_slug = org_slug

    record.encrypted_api_token = encrypt_secret(access_token)
    record.token_hint = make_secret_hint(access_token) or None
    if refresh_token:
        record.encrypted_refresh_token = encrypt_secret(refresh_token)
    record.token_expires_at = _expires_at(
        payload.get("expiresAt", payload.get("expires_at"))
    )
    await session.commit()

    if return_to:
        destination = return_to
    else:
        has_project = await session.scalar(
            select(Project.id).where(Project.workspace_id == workspace_id).limit(1)
        )
        destination = (
            "/manage?tab=integrations&sentry=connected"
            if has_project is not None
            else "/onboarding?sentry=connected"
        )
    return RedirectResponse(
        url=f"{settings.frontend_url.rstrip('/')}{destination}",
        status_code=status.HTTP_302_FOUND,
    )


@router.get("/{integration_id}/projects")
async def list_sentry_projects(
    integration_id: UUID,
    workspace_pair: Annotated[
        tuple[Workspace, WorkspaceMember], Depends(get_current_workspace)
    ],
    session: Annotated[AsyncSession, Depends(get_db_session)],
) -> list[dict[str, Any]]:
    """List the Sentry projects of the connected organization."""
    workspace, _ = workspace_pair
    record = await session.scalar(
        select(ObservabilityIntegration).where(
            ObservabilityIntegration.id == integration_id,
            ObservabilityIntegration.workspace_id == workspace.id,
        )
    )
    if record is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Sentry integration not found",
        )

    service = SentryAppService()
    try:
        return await service.list_organization_projects(session, record)
    except SentryAppError as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=str(exc),
        ) from exc
    finally:
        await service.aclose()


def _expires_at(value: Any) -> datetime:
    return _parse_sentry_expires_at(value)
