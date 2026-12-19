"""Bounded pull-based observability enrichment tools.

The tools query a configured Sentry-compatible or OTLP-compatible HTTP endpoint
with a trace id. They are read-only, timeout-bounded, response-size-bounded, and
scrub every response again before it can reach an LLM.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Awaitable, Callable
from typing import Any, cast
from urllib.parse import urlparse

import httpx
from tenacity import (
    retry,
    retry_if_exception_type,
    stop_after_attempt,
    wait_exponential,
)

from app.config import Settings
from app.core.config_resolver import ResolvedProjectConfig
from app.ingestion.scrubber import scrub_json, scrub_text
from app.observability.sentry_snapshot import build_event_url, merge_api_event

logger = logging.getLogger(__name__)

_RETRYABLE_STATUS = frozenset({408, 429, 500, 502, 503, 504})


class ObservabilityError(RuntimeError):
    """Raised when configured observability enrichment fails."""


class _TransientObservabilityError(Exception):
    pass


class ObservabilityTools:
    def __init__(
        self,
        settings: Settings,
        config: ResolvedProjectConfig,
        *,
        incident_payload: dict[str, Any] | None = None,
        http_client: httpx.AsyncClient | None = None,
        token_provider: Callable[[], Awaitable[str | None]] | None = None,
    ) -> None:
        self._settings = settings
        self._config = config
        self._payload = incident_payload or {}
        self._owns_client = http_client is None
        self._client = http_client or httpx.AsyncClient(timeout=httpx.Timeout(15.0))
        # Optional hook that mints a fresh bearer token per request. Sentry app
        # access tokens expire after 8 hours, so a long run must refresh rather
        # than reuse the token resolved at run start.
        self._token_provider = token_provider
        self._headers = {
            "Accept": "application/json",
            "User-Agent": "VeriFix-Agent",
        }
        if config.observability.api_token:
            self._headers["Authorization"] = f"Bearer {config.observability.api_token}"

    async def aclose(self) -> None:
        if self._owns_client:
            await self._client.aclose()

    async def fetch_otel_spans(self, trace_id: str | None) -> list[dict[str, Any]]:
        if not trace_id:
            return []
        data = await self._fetch({"trace_id": trace_id, "kind": "spans", "limit": 50})
        if data is None:
            return []
        if isinstance(data, list):
            values = data
        elif isinstance(data, dict):
            candidate = data.get("spans") or data.get("data") or data.get("events")
            values = candidate if isinstance(candidate, list) else [data]
        else:
            return []
        cleaned = scrub_json(values)
        if not isinstance(cleaned, list):
            return []
        return [item for item in cleaned[:50] if isinstance(item, dict)]

    async def fetch_surrounding_logs(
        self,
        trace_id: str | None,
        *,
        window_minutes: int = 15,
    ) -> str:
        if trace_id:
            data = await self._fetch(
                {
                    "trace_id": trace_id,
                    "kind": "logs",
                    "window_minutes": max(1, min(window_minutes, 60)),
                    "limit": 200,
                }
            )
            if data is not None:
                text = json.dumps(data, sort_keys=True, default=str)
                return scrub_text(text)[: self._settings.agent_max_tool_chars]
        if not self._payload:
            return "No observability logs available."
        text = json.dumps(self._payload, sort_keys=True, default=str)
        return scrub_text(text)[: self._settings.agent_max_tool_chars]

    async def fetch_sentry_event(
        self,
        snapshot: dict[str, Any],
    ) -> dict[str, Any]:
        """Enrich a Sentry webhook snapshot with the triggering event.

        The webhook handler stores a baseline snapshot; this fills the gaps
        (missing stack trace, clipped frames, breadcrumbs) from the Sentry
        API. Any failure returns the snapshot unchanged.
        """
        org_slug = str(snapshot.get("org_slug") or "")
        issue_id = str(snapshot.get("issue_id") or "")
        api_base = str(snapshot.get("api_base") or "").strip()
        if not org_slug or not issue_id or not api_base:
            return dict(snapshot)
        url = build_event_url(
            api_base,
            org_slug=org_slug,
            issue_id=issue_id,
            event_id=str(snapshot.get("event_id") or "") or None,
        )
        # A bare API base is never a valid target: the event URL always names
        # an organization, an issue and an event.
        if urlparse(url).path.rstrip("/") in ("", "/api/0"):
            return dict(snapshot)
        try:
            response = await self._request(url, {})
        except _TransientObservabilityError as exc:
            logger.warning("sentry.enrichment_failed", extra={"error": str(exc)})
            return dict(snapshot)
        except ObservabilityError as exc:
            logger.warning("sentry.enrichment_failed", extra={"error": str(exc)})
            return dict(snapshot)
        except httpx.HTTPError as exc:
            logger.warning("sentry.enrichment_failed", extra={"error": str(exc)})
            return dict(snapshot)
        try:
            payload = response.json()
        except ValueError:
            logger.warning("sentry.enrichment_non_json")
            return dict(snapshot)
        if not isinstance(payload, dict):
            return dict(snapshot)
        return merge_api_event(snapshot, payload)

    async def _fetch(self, params: dict[str, Any]) -> object | None:
        url = (self._config.observability.api_url or "").strip()
        if not url or urlparse(url).path.rstrip("/") == "/api/0":
            return None
        try:
            response = await self._request(url, params)
        except _TransientObservabilityError as exc:
            raise ObservabilityError(f"Observability request failed after retries: {exc}") from exc
        except httpx.HTTPError as exc:
            raise ObservabilityError(f"Observability request failed: {exc}") from exc
        try:
            return cast(object, response.json())
        except ValueError as exc:
            raise ObservabilityError("Observability returned non-JSON data") from exc

    @retry(
        retry=retry_if_exception_type(_TransientObservabilityError),
        wait=wait_exponential(multiplier=0.2, min=0.2, max=2.0),
        stop=stop_after_attempt(2),
        reraise=True,
    )
    async def _request(
        self,
        url: str,
        params: dict[str, Any],
    ) -> httpx.Response:
        # httpx replaces the URL query with ``params``, so merge by hand to keep
        # a query the caller already put in the URL.
        merged = dict(params)
        query = urlparse(url).query
        if query:
            for pair in query.split("&"):
                key, _, value = pair.partition("=")
                merged.setdefault(key, value)
        headers = self._headers
        if self._token_provider is not None:
            token = await self._token_provider()
            if token:
                headers = {**headers, "Authorization": f"Bearer {token}"}
        response = await self._client.get(url, params=merged, headers=headers)
        if response.status_code in _RETRYABLE_STATUS:
            raise _TransientObservabilityError(f"HTTP {response.status_code}")
        if response.status_code >= 300:
            raise ObservabilityError(f"Observability returned HTTP {response.status_code}")
        return response
