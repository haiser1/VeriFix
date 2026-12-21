"""GitHub OAuth2 login, session issue, and tenant-aware profile endpoints."""

from __future__ import annotations

import hmac
import logging
import re
import secrets
from typing import Annotated, Any
from urllib.parse import urlencode
from uuid import UUID

import httpx
from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from fastapi.responses import JSONResponse, RedirectResponse
from pydantic import BaseModel, Field
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings
from app.core.auth import (
    clear_session_cookie,
    create_session_token,
    get_current_user,
    get_current_workspace,
    get_optional_workspace,
    set_session_cookie,
)
from app.db import Base, get_db_session
from app.models import Project, User, Workspace, WorkspaceMember

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/auth", tags=["auth"])

GITHUB_AUTHORIZE_URL = "https://github.com/login/oauth/authorize"
GITHUB_TOKEN_URL = "https://github.com/login/oauth/access_token"
GITHUB_API_URL = "https://api.github.com"
OAUTH_STATE_TTL_SECONDS = 600
OAUTH_STATE_PREFIX = "oauth:login:"
OAUTH_STATE_COOKIE_NAME = "verifix_oauth_state"
SLUG_MAX_LENGTH = 48


def _settings(request: Request) -> Settings:
    settings: Settings | None = getattr(request.app.state, "settings", None)
    if settings is None:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Settings are not initialized",
        )
    return settings


def _api_base_url(request: Request) -> str:
    """Base URL of this API, used for the OAuth redirect_uri.

    ``BACKEND_PUBLIC_URL`` wins when set; otherwise the URL the request came
    in on is used, so the redirect_uri matches the callback GitHub calls back.
    """
    configured = _settings(request).backend_public_url.strip()
    if configured:
        return configured.rstrip("/")
    return str(request.base_url).rstrip("/")


def slugify_workspace_name(value: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", value.lower()).strip("-")
    return slug[:SLUG_MAX_LENGTH].rstrip("-") or "workspace"


async def _unique_slug(session: AsyncSession, base: str) -> str:
    slug = slugify_workspace_name(base)
    candidate = slug
    suffix = 1
    while True:
        exists = await session.scalar(select(Workspace.id).where(Workspace.slug == candidate))
        if exists is None:
            return candidate
        suffix += 1
        candidate = f"{slug}-{suffix}"


_TENANT_TABLES = (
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


async def _claim_orphan_rows(session: AsyncSession, workspace: Workspace) -> None:
    """Give the first signed-in user the rows created before multi-tenancy.

    A self-hosted install runs single-tenant until the first GitHub user
    appears. Those rows carry no ``workspace_id``; without this handover the
    first user would sign in to an empty dashboard.
    """
    for table_name in _TENANT_TABLES:
        table = Base.metadata.tables[table_name]
        result = await session.execute(
            update(table)
            .where(table.c.workspace_id.is_(None))
            .values(workspace_id=workspace.id)
        )
        claimed = getattr(result, "rowcount", 0)
        if claimed:
            logger.info(
                "Claimed %s orphan %s row(s) for the first workspace",
                claimed,
                table,
            )
    await session.commit()


async def _upsert_user(
    session: AsyncSession,
    profile: dict[str, Any],
    email: str | None,
) -> User:
    github_user_id = int(profile["id"])
    username = str(profile.get("login") or "github-user")
    user = await session.scalar(
        select(User).where(User.github_user_id == github_user_id)
    )
    if user is None:
        user = User(github_user_id=github_user_id, github_username=username)
        session.add(user)
    user.github_username = username
    user.email = email or user.email
    user.avatar_url = profile.get("avatar_url") or user.avatar_url
    await session.commit()
    await session.refresh(user)
    return user


async def _find_user_workspace(session: AsyncSession, user: User) -> Workspace | None:
    """Return the first workspace the signed-in user belongs to, if any."""
    return await session.scalar(
        select(Workspace)
        .join(WorkspaceMember, WorkspaceMember.workspace_id == Workspace.id)
        .where(WorkspaceMember.user_id == user.id)
        .order_by(WorkspaceMember.joined_at.asc(), Workspace.id.asc())
        .limit(1)
    )


@router.get("/github/login")
async def github_login(request: Request) -> RedirectResponse:
    """Start the GitHub OAuth2 flow with a CSRF-protected state token."""
    settings = _settings(request)
    state = secrets.token_urlsafe(32)
    await request.app.state.redis.set(
        f"{OAUTH_STATE_PREFIX}{state}",
        "1",
        ex=OAUTH_STATE_TTL_SECONDS,
    )
    query = urlencode(
        {
            "client_id": settings.github_client_id,
            "state": state,
            "scope": "read:user,user:email",
        }
    )
    response = RedirectResponse(
        url=f"{GITHUB_AUTHORIZE_URL}?{query}",
        status_code=status.HTTP_302_FOUND,
    )
    # Double-submit: the callback only accepts the state that this browser
    # holds, so an attacker cannot feed a victim's GitHub code into our
    # callback with a state of their own.
    response.set_cookie(
        key=OAUTH_STATE_COOKIE_NAME,
        value=state,
        max_age=OAUTH_STATE_TTL_SECONDS,
        httponly=True,
        samesite=settings.session_cookie_samesite,
        secure=(
            settings.frontend_url.startswith("https://")
            or settings.session_cookie_samesite == "none"
        ),
        path="/",
    )
    return response


@router.get("/github/callback")
async def github_callback(
    request: Request,
    code: Annotated[str, Query(min_length=1)],
    state: Annotated[str, Query(min_length=1)],
    session: Annotated[AsyncSession, Depends(get_db_session)],
) -> RedirectResponse:
    """Complete the OAuth2 flow, upsert the user, and set the session cookie."""
    settings = _settings(request)
    redis = request.app.state.redis
    stored = await redis.get(f"{OAUTH_STATE_PREFIX}{state}")
    if stored is None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid or expired OAuth state",
        )
    await redis.delete(f"{OAUTH_STATE_PREFIX}{state}")
    if not hmac.compare_digest(request.cookies.get(OAUTH_STATE_COOKIE_NAME, ""), state):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="OAuth state does not match this browser",
        )

    async with httpx.AsyncClient(timeout=30.0) as client:
        token_response = await client.post(
            GITHUB_TOKEN_URL,
            headers={"Accept": "application/json"},
            data={
                "client_id": settings.github_client_id,
                "client_secret": settings.github_client_secret,
                "code": code,
                "redirect_uri": f"{_api_base_url(request)}/api/v1/auth/github/callback",
            },
        )
        if token_response.status_code >= 400:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="GitHub rejected the authorization code",
            )
        access_token = str(token_response.json().get("access_token") or "")
        if not access_token:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="GitHub returned no access token",
            )

        headers = {
            "Authorization": f"Bearer {access_token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
        }
        user_response = await client.get(f"{GITHUB_API_URL}/user", headers=headers)
        if user_response.status_code >= 400:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Could not load the GitHub profile",
            )
        profile = user_response.json()

        email = profile.get("email")
        if not email:
            emails_response = await client.get(f"{GITHUB_API_URL}/user/emails", headers=headers)
            if emails_response.status_code < 400:
                for entry in emails_response.json() or []:
                    if isinstance(entry, dict) and entry.get("primary"):
                        email = entry.get("email")
                        break

    user = await _upsert_user(session, profile, email)
    workspace = await _find_user_workspace(session, user)
    if workspace is not None:
        await _claim_orphan_rows(session, workspace)
        has_project = await session.scalar(
            select(Project.id).where(Project.workspace_id == workspace.id).limit(1)
        )
        destination = "/projects" if has_project is not None else "/onboarding"
    else:
        destination = "/onboarding"

    response = RedirectResponse(
        url=f"{settings.frontend_url.rstrip('/')}{destination}",
        status_code=status.HTTP_302_FOUND,
    )
    set_session_cookie(
        response,
        create_session_token(
            user.id, workspace.id if workspace is not None else None, settings
        ),
        settings,
    )
    response.delete_cookie(key=OAUTH_STATE_COOKIE_NAME, path="/")
    return response


@router.get("/me")
async def read_current_user(
    request: Request,
    user: Annotated[User, Depends(get_current_user)],
    session: Annotated[AsyncSession, Depends(get_db_session)],
    workspace_pair: Annotated[
        tuple[Workspace, WorkspaceMember] | None, Depends(get_optional_workspace)
    ],
) -> dict[str, Any]:
    """Return the signed-in user with the workspaces they can access."""
    rows = await session.execute(
        select(Workspace, WorkspaceMember)
        .join(WorkspaceMember, WorkspaceMember.workspace_id == Workspace.id)
        .where(WorkspaceMember.user_id == user.id)
        .order_by(WorkspaceMember.joined_at.asc(), Workspace.id.asc())
    )
    workspaces = [
        {
            "id": str(workspace.id),
            "name": workspace.name,
            "slug": workspace.slug,
            "plan_tier": workspace.plan_tier,
            "role": membership.role,
            "is_demo": workspace.is_demo,
        }
        for workspace, membership in rows.all()
    ]
    active_workspace = workspace_pair[0] if workspace_pair is not None else None
    active_membership = workspace_pair[1] if workspace_pair is not None else None
    settings = _settings(request)
    has_projects = False
    if active_workspace is not None:
        has_projects = (
            await session.scalar(
                select(Project.id)
                .where(Project.workspace_id == active_workspace.id)
                .limit(1)
            )
        ) is not None
    return {
        "id": str(user.id),
        "github_user_id": user.github_user_id,
        "github_username": user.github_username,
        "email": user.email,
        "avatar_url": user.avatar_url,
        "created_at": user.created_at.isoformat(),
        "active_workspace_id": (
            str(active_workspace.id) if active_workspace is not None else None
        ),
        "has_workspace": bool(workspaces),
        "active_workspace": (
            {
                "id": str(active_workspace.id),
                "name": active_workspace.name,
                "slug": active_workspace.slug,
                "plan_tier": active_workspace.plan_tier,
                "role": active_membership.role if active_membership is not None else None,
                "is_demo": active_workspace.is_demo,
            }
            if active_workspace is not None
            else None
        ),
        "workspaces": workspaces,
        "has_projects": has_projects,
        "notifications_enabled": settings.enable_notification_integrations,
    }


@router.post("/logout")
async def logout(request: Request) -> JSONResponse:
    """Clear the session cookie."""
    response = JSONResponse(status_code=status.HTTP_200_OK, content={"status": "logged_out"})
    clear_session_cookie(response)
    return response


@router.post("/workspaces/{workspace_id}/activate")
async def activate_workspace(
    workspace_id: UUID,
    request: Request,
    user: Annotated[User, Depends(get_current_user)],
    session: Annotated[AsyncSession, Depends(get_db_session)],
) -> JSONResponse:
    """Switch the session to another workspace the user belongs to.

    The active tenant lives in the signed token, so switching reissues the
    cookie with the new ``workspace_id`` claim. A workspace the user is not a
    member of is rejected.
    """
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
    settings = _settings(request)
    response = JSONResponse(
        status_code=status.HTTP_200_OK,
        content={"status": "workspace_activated", "workspace_id": str(workspace_id)},
    )
    set_session_cookie(
        response,
        create_session_token(user.id, workspace_id, settings),
        settings,
    )
    return response


class WorkspaceCreate(BaseModel):
    name: str = Field(min_length=1, max_length=128)


@router.post("/workspaces", status_code=status.HTTP_201_CREATED)
async def create_workspace(
    payload: WorkspaceCreate,
    request: Request,
    user: Annotated[User, Depends(get_current_user)],
    session: Annotated[AsyncSession, Depends(get_db_session)],
) -> JSONResponse:
    """Create a workspace owned by the signed-in user and activate it."""
    name = payload.name.strip()
    if not name:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Workspace name is required",
        )
    slug = await _unique_slug(session, name)
    workspace = Workspace(name=name, slug=slug, owner_id=user.id)
    session.add(workspace)
    await session.flush()
    session.add(
        WorkspaceMember(workspace_id=workspace.id, user_id=user.id, role="owner")
    )
    await session.commit()
    await session.refresh(workspace)
    await _claim_orphan_rows(session, workspace)

    settings = _settings(request)
    response = JSONResponse(
        status_code=status.HTTP_201_CREATED,
        content={
            "id": str(workspace.id),
            "name": workspace.name,
            "slug": workspace.slug,
            "plan_tier": workspace.plan_tier,
            "role": "owner",
            "is_demo": workspace.is_demo,
        },
    )
    set_session_cookie(
        response,
        create_session_token(user.id, workspace.id, settings),
        settings,
    )
    return response


@router.get("/workspaces")
async def list_workspaces(
    request: Request,
    user: Annotated[User, Depends(get_current_user)],
    session: Annotated[AsyncSession, Depends(get_db_session)],
    workspace_pair: Annotated[
        tuple[Workspace, WorkspaceMember], Depends(get_current_workspace)
    ],
) -> dict[str, Any]:
    """Return the workspace the current request resolves to."""
    workspace, membership = workspace_pair
    return {
        "id": str(workspace.id),
        "name": workspace.name,
        "slug": workspace.slug,
        "plan_tier": workspace.plan_tier,
        "role": membership.role,
        "is_demo": workspace.is_demo,
        "joined_at": membership.joined_at.isoformat(),
    }


__all__ = ["router"]
