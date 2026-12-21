"""Session authentication and multi-tenant workspace guards.

The GitHub OAuth callback exchanges a ``code`` for an access token, loads the
GitHub profile, and stores a signed HS256 JWT in an HttpOnly cookie. The same
token is accepted as ``Authorization: Bearer <jwt>`` so API clients and tests
can call the endpoints without a browser.

The token carries the identity and the active tenant as signed claims:
``sub`` (user id) and ``workspace_id``. A signed claim cannot be tampered
with, so it is the default tenant of every request. ``X-Workspace-ID`` stays
available as an explicit override for API clients and tests, but it is only a
selector: the workspace must be one the user is a member of, otherwise the
request is rejected with ``403 Forbidden``. Membership is therefore always
checked against the database, never trusted from the request.

Until the first GitHub user signs in the deployment runs single-tenant: the
built-in system owner owns a default workspace that holds every row, so a
self-hosted install keeps working without a login. As soon as a real GitHub
user appears, the guards require a session.
"""

from __future__ import annotations

import logging
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Annotated, Any

import jwt
from fastapi import Depends, HTTPException, Request, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings, get_settings
from app.core.tenancy import TenantContext, ensure_system_tenant, is_multi_tenant
from app.db import get_db_session
from app.models import User, Workspace, WorkspaceMember

logger = logging.getLogger(__name__)

SESSION_COOKIE_NAME = "verifix_session"
JWT_ALGORITHM = "HS256"
USER_CLAIM = "sub"
WORKSPACE_CLAIM = "workspace_id"


class AuthError(HTTPException):
    """Authentication or authorization failure with a stable status code."""

    def __init__(self, status_code: int, detail: str) -> None:
        super().__init__(status_code=status_code, detail=detail)


@dataclass(frozen=True)
class SessionClaims:
    """Identity and active tenant carried by a session token."""

    user_id: uuid.UUID
    workspace_id: uuid.UUID | None


def _settings(request: Request) -> Settings:
    settings = getattr(request.app.state, "settings", None)
    return settings or get_settings()


_EPHEMERAL_SECRET_KEY = uuid.uuid4().hex + uuid.uuid4().hex


def _secret_key(settings: Settings) -> str:
    key = settings.jwt_secret_key.strip()
    if not key:
        # Ephemeral key keeps local development working; sessions do not survive
        # a restart, so production must set JWT_SECRET_KEY.
        key = _EPHEMERAL_SECRET_KEY
        logger.warning("JWT_SECRET_KEY is empty; generated an ephemeral signing key.")
    return key


def create_session_token(
    user_id: uuid.UUID,
    workspace_id: uuid.UUID | None,
    settings: Settings,
) -> str:
    """Create a signed session JWT for one user in one workspace."""
    now = datetime.now(UTC)
    payload = {
        USER_CLAIM: str(user_id),
        WORKSPACE_CLAIM: str(workspace_id) if workspace_id is not None else None,
        "iat": int(now.timestamp()),
        "exp": int((now + timedelta(minutes=settings.jwt_expire_minutes)).timestamp()),
    }
    return jwt.encode(payload, _secret_key(settings), algorithm=JWT_ALGORITHM)


def decode_session_token(token: str, settings: Settings) -> SessionClaims:
    """Validate a session JWT and return the identity and tenant it carries."""
    try:
        payload = jwt.decode(token, _secret_key(settings), algorithms=[JWT_ALGORITHM])
    except jwt.PyJWTError as exc:
        raise AuthError(status.HTTP_401_UNAUTHORIZED, "Invalid session token") from exc

    raw_user_id = payload.get(USER_CLAIM)
    if not isinstance(raw_user_id, str):
        raise AuthError(status.HTTP_401_UNAUTHORIZED, "Invalid session token")
    try:
        user_id = uuid.UUID(raw_user_id)
    except ValueError as exc:
        raise AuthError(status.HTTP_401_UNAUTHORIZED, "Invalid session token") from exc

    raw_workspace_id = payload.get(WORKSPACE_CLAIM)
    if raw_workspace_id is None:
        return SessionClaims(user_id=user_id, workspace_id=None)
    if not isinstance(raw_workspace_id, str):
        raise AuthError(status.HTTP_401_UNAUTHORIZED, "Invalid session token")
    try:
        workspace_id = uuid.UUID(raw_workspace_id)
    except ValueError as exc:
        raise AuthError(status.HTTP_401_UNAUTHORIZED, "Invalid session token") from exc
    return SessionClaims(user_id=user_id, workspace_id=workspace_id)


def _extract_token(request: Request) -> str | None:
    cookie = request.cookies.get(SESSION_COOKIE_NAME)
    if cookie:
        return cookie
    header = request.headers.get("authorization", "")
    if header.lower().startswith("bearer "):
        return header[7:].strip() or None
    return None


def _requested_workspace_id(request: Request) -> uuid.UUID | None:
    """Read the optional ``X-Workspace-ID`` override."""
    raw = request.headers.get("x-workspace-id")
    if not raw:
        return None
    try:
        return uuid.UUID(raw.strip())
    except ValueError as exc:
        raise AuthError(status.HTTP_403_FORBIDDEN, "Invalid workspace id") from exc


async def _resolve_membership(
    session: AsyncSession,
    user_id: uuid.UUID,
    workspace_id: uuid.UUID | None,
    *,
    require: bool = True,
) -> tuple[Workspace, WorkspaceMember] | None:
    """Return the workspace and the membership granting access to it."""
    stmt = select(WorkspaceMember).where(WorkspaceMember.user_id == user_id)
    if workspace_id is not None:
        stmt = stmt.where(WorkspaceMember.workspace_id == workspace_id)

    membership = await session.scalar(
        stmt.order_by(WorkspaceMember.joined_at.asc(), WorkspaceMember.id.asc()).limit(1)
    )
    if membership is None:
        if workspace_id is not None:
            raise AuthError(status.HTTP_403_FORBIDDEN, "Not a member of this workspace")
        if not require:
            return None
        raise AuthError(status.HTTP_403_FORBIDDEN, "User has no workspace")

    workspace = await session.get(Workspace, membership.workspace_id)
    if workspace is None:
        raise AuthError(status.HTTP_403_FORBIDDEN, "Workspace not found")
    return workspace, membership


async def get_current_user(
    request: Request,
    session: Annotated[AsyncSession, Depends(get_db_session)],
) -> User:
    """Load the authenticated user from the session cookie or bearer token."""
    token = _extract_token(request)
    if not token:
        raise AuthError(status.HTTP_401_UNAUTHORIZED, "Authentication required")
    claims = decode_session_token(token, _settings(request))
    user = await session.get(User, claims.user_id)
    if user is None:
        raise AuthError(status.HTTP_401_UNAUTHORIZED, "Unknown session user")
    return user


async def get_current_workspace(
    request: Request,
    user: Annotated[User, Depends(get_current_user)],
    session: Annotated[AsyncSession, Depends(get_db_session)],
) -> tuple[Workspace, WorkspaceMember]:
    """Resolve the active workspace for the current user and verify membership.

    The signed ``workspace_id`` claim is the default. ``X-Workspace-ID`` may
    point at another workspace the user belongs to; it is never trusted on its
    own, because the membership lookup below always runs.
    """
    claims = decode_session_token(
        _extract_token(request) or "", _settings(request)
    )
    requested = _requested_workspace_id(request) or claims.workspace_id
    resolved = await _resolve_membership(session, user.id, requested)
    if resolved is None:
        raise AuthError(status.HTTP_403_FORBIDDEN, "User has no workspace")
    return resolved


async def resolve_session_workspace(
    request: Request,
    session: AsyncSession,
) -> tuple[Workspace, WorkspaceMember]:
    """Resolve the active workspace of the session without FastAPI dependencies."""
    token = _extract_token(request)
    if not token:
        raise AuthError(status.HTTP_401_UNAUTHORIZED, "Authentication required")
    claims = decode_session_token(token, _settings(request))
    user = await session.get(User, claims.user_id)
    if user is None:
        raise AuthError(status.HTTP_401_UNAUTHORIZED, "Unknown session user")
    requested = _requested_workspace_id(request) or claims.workspace_id
    resolved = await _resolve_membership(session, user.id, requested)
    if resolved is None:
        raise AuthError(status.HTTP_403_FORBIDDEN, "User has no workspace")
    return resolved


async def get_optional_workspace(
    request: Request,
    user: Annotated[User, Depends(get_current_user)],
    session: Annotated[AsyncSession, Depends(get_db_session)],
) -> tuple[Workspace, WorkspaceMember] | None:
    """Resolve the active workspace, or None for a user still onboarding."""
    claims = decode_session_token(_extract_token(request) or "", _settings(request))
    requested = _requested_workspace_id(request) or claims.workspace_id
    return await _resolve_membership(session, user.id, requested, require=False)


DEMO_WORKSPACE_FORBIDDEN = (
    "This action is disabled in the demo workspace. Create a real workspace to "
    "configure integrations or keys."
)


async def require_real_workspace(
    tenant: Annotated[TenantContext, Depends(get_current_tenant)],
) -> TenantContext:
    """Reject external configuration mutations inside a demo workspace.

    Demo workspaces are seeded and read-only for anything that reaches outside
    the workspace (connectors, API keys, members, repo-backed projects). Core
    evaluation flows - incidents, traces, and local approve/reject - stay open.
    """
    if tenant.workspace.is_demo:
        raise AuthError(status.HTTP_403_FORBIDDEN, DEMO_WORKSPACE_FORBIDDEN)
    return tenant


async def require_real_workspace_pair(
    workspace_pair: Annotated[
        tuple[Workspace, WorkspaceMember], Depends(get_current_workspace)
    ],
) -> tuple[Workspace, WorkspaceMember]:
    """Connector-install variant of :func:`require_real_workspace`."""
    workspace, _ = workspace_pair
    if workspace.is_demo:
        raise AuthError(status.HTTP_403_FORBIDDEN, DEMO_WORKSPACE_FORBIDDEN)
    return workspace_pair


async def get_current_tenant(
    request: Request,
    session: Annotated[AsyncSession, Depends(get_db_session)],
) -> TenantContext:
    """Resolve the tenant of the request.

    Signed-in callers get the workspace named by the token claim (or by the
    validated ``X-Workspace-ID`` override). Callers without a session only pass
    when the deployment has never had a GitHub user, in which case the built-in
    system owner holds every row.
    """
    token = _extract_token(request)
    if not token:
        if await is_multi_tenant(session):
            raise AuthError(status.HTTP_401_UNAUTHORIZED, "Authentication required")
        user, workspace = await ensure_system_tenant(session)
        member = await session.scalar(
            select(WorkspaceMember).where(
                WorkspaceMember.workspace_id == workspace.id,
                WorkspaceMember.user_id == user.id,
            )
        )
        if member is None:
            raise AuthError(status.HTTP_403_FORBIDDEN, "Workspace not found")
        return TenantContext(
            workspace=workspace,
            member=member,
            user=user,
            single_tenant=True,
        )

    claims = decode_session_token(token, _settings(request))
    session_user = await session.get(User, claims.user_id)
    if session_user is None:
        raise AuthError(status.HTTP_401_UNAUTHORIZED, "Unknown session user")

    requested = _requested_workspace_id(request) or claims.workspace_id
    resolved = await _resolve_membership(session, session_user.id, requested)
    if resolved is None:
        raise AuthError(status.HTTP_403_FORBIDDEN, "User has no workspace")
    workspace, member = resolved
    return TenantContext(
        workspace=workspace,
        member=member,
        user=session_user,
        single_tenant=False,
    )


def set_session_cookie(response: Any, token: str, settings: Settings) -> None:
    """Attach the HttpOnly session cookie to an OAuth callback response."""
    response.set_cookie(
        key=SESSION_COOKIE_NAME,
        value=token,
        max_age=settings.jwt_expire_minutes * 60,
        httponly=True,
        samesite=settings.session_cookie_samesite,
        secure=(
            settings.frontend_url.startswith("https://")
            or settings.session_cookie_samesite == "none"
        ),
        path="/",
    )


def clear_session_cookie(response: Any) -> None:
    """Remove the session cookie."""
    response.delete_cookie(key=SESSION_COOKIE_NAME, path="/")
