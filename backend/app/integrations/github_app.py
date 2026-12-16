"""GitHub App authentication: App JWT and installation access tokens.

The App JWT is signed with the App's RSA private key (``GITHUB_PRIVATE_KEY``)
and identifies the App itself. Exchange it for a short-lived installation
token to act on one installation's repositories. Installation tokens are cached
in Redis so a burst of remediations does not hammer the GitHub API.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import jwt

from app.config import Settings, get_settings

logger = logging.getLogger(__name__)

GITHUB_API_URL = "https://api.github.com"
APP_JWT_LIFETIME_SECONDS = 540
APP_JWT_CLOCK_SKEW_SECONDS = 60
INSTALLATION_TOKEN_TTL_SECONDS = 3000
INSTALLATION_TOKEN_CACHE_PREFIX = "gh:inst_token:"


class GitHubAppError(RuntimeError):
    """Raised when the GitHub App API rejects a request."""


def normalize_private_key(raw: str) -> str:
    """Accept a pasted multi-line PEM or a ``\\n``-escaped single-line PEM."""
    key = raw.strip()
    if not key:
        return ""
    if "\\n" in key:
        key = key.replace("\\n", "\n")
    if "-----BEGIN" in key and not key.endswith("\n"):
        key += "\n"
    return key


def generate_app_jwt(settings: Settings | None = None) -> str:
    """Create the RS256 App JWT GitHub expects on installation endpoints."""
    effective = settings or get_settings()
    now = datetime.now(UTC)
    payload = {
        "iat": int((now - timedelta(seconds=APP_JWT_CLOCK_SKEW_SECONDS)).timestamp()),
        "exp": int((now + timedelta(seconds=APP_JWT_LIFETIME_SECONDS)).timestamp()),
        "iss": effective.github_app_id,
    }
    private_key = normalize_private_key(effective.github_private_key)
    if not private_key:
        raise GitHubAppError("GITHUB_PRIVATE_KEY is not configured")
    try:
        return jwt.encode(payload, private_key, algorithm="RS256")
    except (ValueError, TypeError) as exc:
        raise GitHubAppError(f"Could not sign the GitHub App JWT: {exc}") from exc


class GitHubAppService:
    """Client for the GitHub App installation flow."""

    def __init__(
        self,
        settings: Settings | None = None,
        redis_client: Any | None = None,
        http_client: httpx.AsyncClient | None = None,
        *,
        redis: Any | None = None,
    ) -> None:
        self._settings = settings or get_settings()
        self._redis = redis_client if redis_client is not None else redis
        self._owns_client = http_client is None
        self._client = http_client or httpx.AsyncClient(
            base_url=self._settings.github_api_url or GITHUB_API_URL,
            timeout=30.0,
        )

    async def aclose(self) -> None:
        if self._owns_client:
            await self._client.aclose()

    @property
    def api_url(self) -> str:
        return self._settings.github_api_url or GITHUB_API_URL

    def generate_app_jwt(self) -> str:
        """Create the RS256 App JWT GitHub expects on installation endpoints."""
        return generate_app_jwt(self._settings)

    async def get_installation_token(self, installation_id: int) -> str:
        """Return a valid installation token, using the Redis cache when warm."""
        cache_key = f"{INSTALLATION_TOKEN_CACHE_PREFIX}{installation_id}"
        if self._redis is not None:
            cached = await self._redis.get(cache_key)
            if cached:
                return cached.decode() if isinstance(cached, bytes) else str(cached)

        app_jwt = self.generate_app_jwt()
        try:
            response = await self._client.post(
                f"{self.api_url.rstrip('/')}/app/installations/{installation_id}/access_tokens",
                headers={
                    "Authorization": f"Bearer {app_jwt}",
                    "Accept": "application/vnd.github+json",
                    "X-GitHub-Api-Version": "2022-11-28",
                },
            )
        except httpx.HTTPError as exc:
            raise GitHubAppError(f"Could not reach the GitHub App API: {exc}") from exc
        if response.status_code >= 400:
            raise GitHubAppError(
                f"GitHub installation token request failed ({response.status_code})"
            )
        token = str(response.json().get("token") or "")
        if not token:
            raise GitHubAppError("GitHub returned an empty installation token")

        if self._redis is not None:
            try:
                await self._redis.set(
                    cache_key,
                    token,
                    ex=INSTALLATION_TOKEN_TTL_SECONDS,
                )
            except Exception as exc:  # noqa: BLE001 - cache misses must not fail the call
                logger.warning("Could not cache the GitHub installation token: %s", exc)
        return token

    async def list_installation_repositories(self, installation_id: int) -> list[dict[str, Any]]:
        """List the repositories the installation can access."""
        token = await self.get_installation_token(installation_id)
        try:
            response = await self._client.get(
                f"{self.api_url.rstrip('/')}/installation/repositories",
                params={"per_page": 100},
                headers={
                    "Authorization": f"Bearer {token}",
                    "Accept": "application/vnd.github+json",
                    "X-GitHub-Api-Version": "2022-11-28",
                },
            )
        except httpx.HTTPError as exc:
            raise GitHubAppError(f"Could not reach the GitHub API: {exc}") from exc
        if response.status_code >= 400:
            raise GitHubAppError(
                f"GitHub repository listing failed ({response.status_code})"
            )
        payload = response.json()
        repositories = payload.get("repositories") if isinstance(payload, dict) else None
        if not isinstance(repositories, list):
            return []
        return [
            {
                "id": repo.get("id"),
                "full_name": repo.get("full_name"),
                "default_branch": repo.get("default_branch"),
                "private": repo.get("private"),
                "html_url": repo.get("html_url"),
            }
            for repo in repositories
            if isinstance(repo, dict)
        ]

    async def get_installation(self, installation_id: int) -> dict[str, Any]:
        """Load one installation's account details with the App JWT."""
        app_jwt = self.generate_app_jwt()
        try:
            response = await self._client.get(
                f"{self.api_url.rstrip('/')}/app/installations/{installation_id}",
                headers={
                    "Authorization": f"Bearer {app_jwt}",
                    "Accept": "application/vnd.github+json",
                    "X-GitHub-Api-Version": "2022-11-28",
                },
            )
        except httpx.HTTPError as exc:
            raise GitHubAppError(f"Could not reach the GitHub App API: {exc}") from exc
        if response.status_code >= 400:
            raise GitHubAppError(
                f"GitHub installation lookup failed ({response.status_code})"
            )
        payload = response.json()
        return payload if isinstance(payload, dict) else {}


async def get_installation_token(
    installation_id: int,
    settings: Settings | None = None,
    redis_client: Any | None = None,
    *,
    redis: Any | None = None,
    http_client: httpx.AsyncClient | None = None,
) -> str:
    """Convenience wrapper around ``GitHubAppService.get_installation_token``."""
    service = GitHubAppService(
        settings=settings,
        redis_client=redis_client,
        http_client=http_client,
        redis=redis,
    )
    try:
        return await service.get_installation_token(installation_id)
    finally:
        await service.aclose()


async def list_installation_repositories(
    installation_id: int,
    settings: Settings | None = None,
    redis_client: Any | None = None,
    *,
    redis: Any | None = None,
    http_client: httpx.AsyncClient | None = None,
) -> list[dict[str, Any]]:
    """Convenience wrapper around ``GitHubAppService.list_installation_repositories``."""
    service = GitHubAppService(
        settings=settings,
        redis_client=redis_client,
        http_client=http_client,
        redis=redis,
    )
    try:
        return await service.list_installation_repositories(installation_id)
    finally:
        await service.aclose()
