"""Sentry Public Integration: authorization exchange and token refresh.

Sentry app installations hand out an access token plus a refresh token. The
access token is short-lived, so the stored pair is refreshed automatically
before it expires and persisted back to the database (both halves encrypted
with Fernet).
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import quote

import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings, get_settings
from app.core.security import decrypt_secret, encrypt_secret, make_secret_hint
from app.db import SessionFactory
from app.models import ObservabilityIntegration

logger = logging.getLogger(__name__)

SENTRY_API_URL = "https://sentry.io/api/0"
REFRESH_BUFFER_SECONDS = 300
DEFAULT_TOKEN_TTL_SECONDS = 8 * 60 * 60
_REFRESH_LOCKS: dict[str, asyncio.Lock] = {}


class SentryAppError(RuntimeError):
    """Raised when the Sentry API rejects a request."""


def _lock_for(integration_id: str) -> asyncio.Lock:
    lock = _REFRESH_LOCKS.get(integration_id)
    if lock is None:
        lock = asyncio.Lock()
        _REFRESH_LOCKS[integration_id] = lock
    return lock


class SentryAppService:
    """Client for the Sentry Public Integration install flow."""

    def __init__(
        self,
        settings: Settings | None = None,
        http_client: httpx.AsyncClient | None = None,
    ) -> None:
        self._settings = settings or get_settings()
        self._owns_client = http_client is None
        self._client = http_client or httpx.AsyncClient(timeout=30.0)

    async def aclose(self) -> None:
        if self._owns_client:
            await self._client.aclose()

    async def exchange_authorization_code(
        self, installation_uuid: str, code: str
    ) -> dict[str, Any]:
        """Exchange the install callback code for an access/refresh token pair."""
        return await self._authorize(
            installation_uuid,
            {
                "grant_type": "authorization_code",
                "code": code,
                "client_id": self._settings.sentry_client_id,
                "client_secret": self._settings.sentry_client_secret,
            },
        )

    async def refresh_access_token(
        self,
        installation_uuid: str,
        refresh_token: str,
    ) -> dict[str, Any]:
        """Exchange a refresh token for a new access/refresh token pair."""
        return await self._authorize(
            installation_uuid,
            {
                "grant_type": "refresh_token",
                "refresh_token": refresh_token,
                "client_id": self._settings.sentry_client_id,
                "client_secret": self._settings.sentry_client_secret,
            },
        )

    async def _authorize(
        self, installation_uuid: str, payload: dict[str, Any]
    ) -> dict[str, Any]:
        url = f"{SENTRY_API_URL}/sentry-app-installations/{installation_uuid}/authorizations/"
        try:
            response = await self._client.post(url, data=payload)
        except httpx.HTTPError as exc:
            raise SentryAppError(f"Could not reach the Sentry API: {exc}") from exc
        if response.status_code >= 400:
            raise SentryAppError(
                f"Sentry authorization request failed ({response.status_code})"
            )
        data = response.json()
        return data if isinstance(data, dict) else {}

    async def list_organization_projects(
        self,
        db: AsyncSession,
        integration: ObservabilityIntegration,
    ) -> list[dict[str, Any]]:
        """List the Sentry projects of the connected organization."""
        token = await get_valid_sentry_token(db, integration)
        org_slug = integration.org_slug
        if not org_slug:
            return []
        try:
            response = await self._client.get(
                f"{SENTRY_API_URL}/organizations/{org_slug}/projects/",
                headers={"Authorization": f"Bearer {token}"},
            )
        except httpx.HTTPError as exc:
            raise SentryAppError(f"Could not reach the Sentry API: {exc}") from exc
        if response.status_code >= 400:
            raise SentryAppError(f"Sentry project listing failed ({response.status_code})")
        payload = response.json()
        if not isinstance(payload, list):
            return []
        return [
            {
                "id": project.get("id"),
                "slug": project.get("slug"),
                "name": project.get("name"),
                "platform": project.get("platform"),
            }
            for project in payload
            if isinstance(project, dict)
        ]

    @staticmethod
    async def get_valid_sentry_token(
        db: AsyncSession,
        integration: ObservabilityIntegration,
    ) -> str:
        """Return a usable Sentry token, refreshing the stored pair when needed."""
        return await get_valid_sentry_token(db, integration)


async def exchange_authorization_code(
    installation_uuid: str,
    code: str,
    settings: Settings | None = None,
    *,
    http_client: httpx.AsyncClient | None = None,
) -> dict[str, Any]:
    """Convenience wrapper around ``SentryAppService.exchange_authorization_code``."""
    service = SentryAppService(settings=settings, http_client=http_client)
    try:
        return await service.exchange_authorization_code(installation_uuid, code)
    finally:
        await service.aclose()


async def list_organization_projects(
    db: AsyncSession,
    integration: ObservabilityIntegration,
    settings: Settings | None = None,
    *,
    http_client: httpx.AsyncClient | None = None,
) -> list[dict[str, Any]]:
    """Convenience wrapper around ``SentryAppService.list_organization_projects``."""
    service = SentryAppService(settings=settings, http_client=http_client)
    try:
        return await service.list_organization_projects(db, integration)
    finally:
        await service.aclose()


def _expires_soon(integration: ObservabilityIntegration, now: datetime) -> bool:
    if integration.token_expires_at is None:
        return True
    expires_at = integration.token_expires_at
    if expires_at.tzinfo is None:
        expires_at = expires_at.replace(tzinfo=UTC)
    return expires_at <= now + timedelta(seconds=REFRESH_BUFFER_SECONDS)


async def get_valid_sentry_token(
    db: AsyncSession,
    integration: ObservabilityIntegration,
) -> str:
    """Return a usable Sentry token, refreshing the stored pair when needed."""
    if integration.auth_mode == "manual_token":
        return decrypt_secret(integration.encrypted_api_token or "")

    if not integration.installation_uuid:
        raise SentryAppError("Sentry integration has no installation uuid")

    now = datetime.now(UTC)
    if not _expires_soon(integration, now):
        return decrypt_secret(integration.encrypted_api_token or "")

    async with _lock_for(str(integration.id)):
        # Another worker may have refreshed the row while we waited for the lock.
        await db.refresh(integration)
        now = datetime.now(UTC)
        if not _expires_soon(integration, now):
            return decrypt_secret(integration.encrypted_api_token or "")

        refresh_token = decrypt_secret(integration.encrypted_refresh_token or "")
        service = SentryAppService()
        try:
            payload = await service.refresh_access_token(
                integration.installation_uuid, refresh_token
            )
        finally:
            await service.aclose()

        access_token = str(payload.get("token") or payload.get("access_token") or "")
        if not access_token:
            raise SentryAppError("Sentry returned no access token")
        new_refresh_token = str(
            payload.get("refreshToken")
            or payload.get("refresh_token")
            or refresh_token
        )
        expires_at = payload.get("expiresAt", payload.get("expires_at"))
        integration.encrypted_api_token = encrypt_secret(access_token)
        integration.token_hint = make_secret_hint(access_token) or None
        if new_refresh_token:
            integration.encrypted_refresh_token = encrypt_secret(new_refresh_token)
        integration.token_expires_at = parse_expires_at(expires_at)
        await db.commit()
        return access_token


def sentry_token_provider(
    session_factory: SessionFactory,
    workspace_id: Any,
    *,
    installation_uuid: str | None = None,
    org_slug: str | None = None,
) -> Callable[[], Awaitable[str | None]]:
    """Return an async callable that mints a fresh Sentry token per request.

    ``ObservabilityTools`` holds only a resolved ``ResolvedProjectConfig``, so
    the fresh token cannot come from there. This resolves the workspace's
    Sentry Public Integration row in its own session, refreshing the stored
    access/refresh pair under the existing per-integration lock. Any failure
    yields ``None`` so the tool falls back to the run-start token.
    """

    async def _provider() -> str | None:
        try:
            async with session_factory() as session:
                stmt = select(ObservabilityIntegration).where(
                    ObservabilityIntegration.workspace_id == workspace_id,
                    ObservabilityIntegration.auth_mode == "sentry_app",
                )
                if installation_uuid:
                    stmt = stmt.where(
                        ObservabilityIntegration.installation_uuid == installation_uuid
                    )
                if org_slug:
                    stmt = stmt.where(ObservabilityIntegration.org_slug == org_slug)
                integration = await session.scalar(
                    stmt.order_by(ObservabilityIntegration.created_at.asc()).limit(1)
                )
                if integration is None:
                    return None
                return await get_valid_sentry_token(session, integration)
        except Exception as exc:  # noqa: BLE001 - enrichment is best effort
            logger.warning("sentry.token_refresh_failed", extra={"error": str(exc)})
            return None

    return _provider


async def fetch_issue_latest_event(
    db: AsyncSession,
    integration: ObservabilityIntegration,
    issue_id: str,
    *,
    http_client: httpx.AsyncClient | None = None,
) -> dict[str, Any]:
    """Fetch the latest event for an issue with the integration's token."""
    token = await get_valid_sentry_token(db, integration)
    api_base = (integration.api_url or SENTRY_API_URL).rstrip("/")
    if not api_base.endswith("/api/0"):
        api_base = f"{api_base}/api/0"
    url = f"{api_base}/issues/{quote(issue_id, safe='')}/events/latest/"
    owns_client = http_client is None
    client = http_client or httpx.AsyncClient(timeout=30.0)
    try:
        try:
            response = await client.get(
                url, headers={"Authorization": f"Bearer {token}"}
            )
        except httpx.HTTPError as exc:
            raise SentryAppError(f"Could not reach the Sentry API: {exc}") from exc
        if response.status_code >= 400:
            raise SentryAppError(
                f"Sentry event fetch failed ({response.status_code})"
            )
        payload = response.json()
        if not isinstance(payload, dict):
            raise SentryAppError("Sentry returned an invalid event payload")
        return payload
    finally:
        if owns_client:
            await client.aclose()


def parse_expires_at(value: Any) -> datetime:
    if isinstance(value, (int, float)):
        timestamp = float(value)
        if timestamp > 1_000_000_000_000:
            timestamp /= 1000.0
        return datetime.fromtimestamp(timestamp, tz=UTC)
    if isinstance(value, str) and value:
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            parsed = None
        if parsed is not None:
            return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)
    return datetime.now(UTC) + timedelta(seconds=DEFAULT_TOKEN_TTL_SECONDS)
