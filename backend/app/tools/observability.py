"""Bounded pull-based observability enrichment tools.

The tools query a configured Sentry-compatible or OTLP-compatible HTTP endpoint
with a trace id. They are read-only, timeout-bounded, response-size-bounded, and
scrub every response again before it can reach an LLM.
"""

from __future__ import annotations

import json
import logging
from typing import Any, cast
from urllib.parse import quote, urlparse, urlsplit

import httpx
from tenacity import (
    retry,
    retry_if_exception_type,
    stop_after_attempt,
    wait_exponential,
)

from app.config import Settings
from app.core.config_resolver import ResolvedProjectConfig
from app.ingestion.parsers import PayloadParseError, parse_payload
from app.ingestion.scrubber import scrub_json, scrub_text

logger = logging.getLogger(__name__)

_RETRYABLE_STATUS = frozenset({408, 429, 500, 502, 503, 504})
_SENTRY_DEFAULT_API_BASE = "https://sentry.io/api/0"
_SENTRY_TIMEOUT = httpx.Timeout(5.0, connect=2.0)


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
        sentry_snapshot: dict[str, Any] | None = None,
        http_client: httpx.AsyncClient | None = None,
    ) -> None:
        self._settings = settings
        self._config = config
        self._payload = incident_payload or {}
        payload_snapshot = self._payload.get("sentry_snapshot")
        if isinstance(sentry_snapshot, dict) and sentry_snapshot:
            self._sentry_snapshot = dict(sentry_snapshot)
        elif isinstance(payload_snapshot, dict):
            self._sentry_snapshot = dict(payload_snapshot)
        elif any(key in self._payload for key in ("issue_id", "org_slug")):
            self._sentry_snapshot = dict(self._payload)
        else:
            self._sentry_snapshot = {}
        self._owns_client = http_client is None
        self._client = http_client or httpx.AsyncClient(timeout=httpx.Timeout(15.0))
        self._headers = {
            "Accept": "application/json",
            "User-Agent": "VeriFix-Agent",
        }
        if config.observability.api_token:
            self._headers["Authorization"] = f"Bearer {config.observability.api_token}"

    async def aclose(self) -> None:
        if self._owns_client:
            await self._client.aclose()

    async def fetch_sentry_context(
        self,
        snapshot: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Enrich a persisted Sentry webhook snapshot with bounded API data.

        Any failure returns the baseline snapshot unchanged so remediation can
        continue without observability access.
        """
        baseline = snapshot if snapshot is not None else self._sentry_snapshot
        if not baseline:
            return {}
        org_slug = _text(
            baseline.get("org_slug")
            or baseline.get("organization_slug")
            or baseline.get("organization_id_or_slug")
            or self._config.observability.org_slug
        )
        issue_id = _text(baseline.get("issue_id"))
        api_base = self._sentry_endpoint_base(baseline)
        if not org_slug or not issue_id or api_base is None:
            _log_sentry_enrichment("skipped", reason="missing_sentry_identifiers")
            return baseline

        event_id = _text(baseline.get("event_id")) or "latest"
        url = (
            f"{api_base}/organizations/{quote(org_slug, safe='')}"
            f"/issues/{quote(issue_id, safe='')}"
            f"/events/{quote(event_id, safe='')}/"
        )
        try:
            response = await self._client.get(
                url,
                params={"collapse": "adjacentEvents"},
                headers=self._headers,
                timeout=_SENTRY_TIMEOUT,
            )
        except Exception as exc:
            _log_sentry_enrichment(
                "failed",
                reason="network_error",
                error_type=type(exc).__name__,
            )
            return baseline
        if response.status_code >= 300:
            _log_sentry_enrichment(
                "failed",
                reason="redirect" if response.status_code < 400 else "http_error",
                status=response.status_code,
            )
            return baseline
        try:
            payload = response.json()
        except ValueError:
            _log_sentry_enrichment(
                "failed",
                reason="non_json",
                status=response.status_code,
            )
            return baseline
        if not isinstance(payload, dict):
            _log_sentry_enrichment(
                "failed",
                reason="invalid_json",
                status=response.status_code,
            )
            return baseline
        return _merge_sentry_snapshot(baseline, scrub_json(payload))

    async def enrich_sentry_context(
        self,
        snapshot: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        return await self.fetch_sentry_context(snapshot)

    def _sentry_endpoint_base(self, snapshot: dict[str, Any]) -> str | None:
        raw = (
            snapshot.get("api_base")
            or snapshot.get("api_url")
            or self._config.observability.api_url
            or _SENTRY_DEFAULT_API_BASE
        )
        text = _text(raw)
        if not text:
            return None
        parsed = urlsplit(text if "://" in text else f"https://{text}")
        if parsed.scheme not in {"http", "https"} or not parsed.netloc:
            return None
        path = parsed.path.rstrip("/")
        if path in {"", "/api/0"}:
            path = "/api/0"
        elif not path.endswith("/api/0"):
            return None
        return f"{parsed.scheme}://{parsed.netloc}{path}"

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
        response = await self._client.get(url, params=params, headers=self._headers)
        if response.status_code in _RETRYABLE_STATUS:
            raise _TransientObservabilityError(f"HTTP {response.status_code}")
        if response.status_code >= 300:
            raise ObservabilityError(f"Observability returned HTTP {response.status_code}")
        return response


def _text(value: Any) -> str | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, (str, int)):
        text = str(value).strip()
        return text or None
    return None


def _log_sentry_enrichment(
    outcome: str,
    *,
    reason: str,
    status: int | None = None,
    error_type: str | None = None,
) -> None:
    fields: dict[str, Any] = {
        "event": f"observability.sentry_enrichment_{outcome}",
        "reason": reason,
        "status": status,
        "error_type": error_type,
    }
    if outcome == "failed":
        logger.warning("observability.sentry_enrichment_failed", extra=fields)
    else:
        logger.info("observability.sentry_enrichment_skipped", extra=fields)


def _exception_frames(exception: Any) -> list[dict[str, Any]]:
    if not isinstance(exception, dict):
        return []
    values = exception.get("values")
    if not isinstance(values, list):
        return []
    for value in reversed(values):
        stacktrace = value.get("stacktrace") if isinstance(value, dict) else None
        frames = stacktrace.get("frames") if isinstance(stacktrace, dict) else None
        if isinstance(frames, list):
            return [frame for frame in frames if isinstance(frame, dict)]
    return []


def _event_exception(event: dict[str, Any]) -> dict[str, Any] | None:
    exception = event.get("exception")
    if isinstance(exception, dict) and isinstance(exception.get("values"), list):
        return exception
    entries = event.get("entries")
    if isinstance(entries, list):
        for entry in entries:
            if not isinstance(entry, dict) or entry.get("type") != "exception":
                continue
            data = entry.get("data")
            if isinstance(data, dict) and isinstance(data.get("values"), list):
                return {"values": data["values"]}
    return None


def _frames_need_replacement(exception: Any, frames: Any) -> bool:
    if not isinstance(frames, list) or not frames:
        return True
    for frame in frames:
        if not isinstance(frame, dict):
            continue
        context_line = frame.get("context_line")
        if not isinstance(context_line, str) or not context_line.strip():
            return True
        if "{snip}" in context_line:
            return True
    for raw in _exception_frames(exception):
        context_line = _text(raw.get("context_line")) or _text(raw.get("contextLine")) or ""
        if "{snip}" in context_line:
            return True
        has_context = any(
            raw.get(key) not in (None, "", [], {})
            for key in ("context", "pre_context", "post_context")
        )
        if not has_context:
            return True
    return False


def _event_request(event: dict[str, Any]) -> dict[str, Any] | None:
    request = event.get("request")
    if isinstance(request, dict) and request:
        return request
    entries = event.get("entries")
    if isinstance(entries, list):
        for entry in entries:
            if not isinstance(entry, dict) or entry.get("type") != "request":
                continue
            data = entry.get("data")
            if isinstance(data, dict) and data:
                return data
    return None


def _event_breadcrumbs(event: dict[str, Any]) -> list[dict[str, Any]]:
    raw = event.get("breadcrumbs")
    if isinstance(raw, dict) and isinstance(raw.get("values"), list):
        values = [item for item in raw["values"] if isinstance(item, dict)]
        if values:
            return values
    elif isinstance(raw, list):
        values = [item for item in raw if isinstance(item, dict)]
        if values:
            return values
    entries = event.get("entries")
    if isinstance(entries, list):
        for entry in entries:
            if not isinstance(entry, dict) or entry.get("type") != "breadcrumbs":
                continue
            data = entry.get("data")
            raw_values = data.get("values") if isinstance(data, dict) else data
            if isinstance(raw_values, list):
                values = [item for item in raw_values if isinstance(item, dict)]
                if values:
                    return values
    return []


def _tag_key(item: Any) -> tuple[str, str]:
    if isinstance(item, dict) and item.get("key") is not None:
        return ("key", str(item["key"]))
    return ("value", json.dumps(item, sort_keys=True, default=str))


def _merge_tags(existing: Any, incoming: Any) -> Any:
    if not existing:
        return incoming
    if not incoming:
        return existing
    if isinstance(existing, dict) and isinstance(incoming, dict):
        return {**existing, **incoming}
    if isinstance(existing, list) and isinstance(incoming, list):
        merged = list(existing)
        seen = {_tag_key(item) for item in merged}
        for item in incoming:
            key = _tag_key(item)
            if key not in seen:
                seen.add(key)
                merged.append(item)
        return merged
    if isinstance(existing, list) and isinstance(incoming, dict):
        merged = list(existing)
        seen = {_tag_key(item) for item in merged}
        for key, value in incoming.items():
            item = {"key": str(key), "value": value}
            tag_key = _tag_key(item)
            if tag_key not in seen:
                seen.add(tag_key)
                merged.append(item)
        return merged
    if isinstance(existing, dict) and isinstance(incoming, list):
        merged_tags = dict(existing)
        for item in incoming:
            if isinstance(item, dict) and item.get("key") is not None:
                merged_tags.setdefault(str(item["key"]), item.get("value"))
        return merged_tags
    return existing


def _merge_release(existing: Any, incoming: Any) -> Any:
    if not existing:
        return incoming
    if not incoming:
        return existing
    if isinstance(existing, dict) and isinstance(incoming, dict):
        return {**existing, **incoming}
    if isinstance(existing, dict):
        return existing
    if isinstance(incoming, dict):
        merged = dict(incoming)
        if not merged.get("version") and isinstance(existing, str):
            merged["version"] = existing
        return merged
    return existing


_SENTRY_EVENT_KEYS = frozenset(
    {
        "breadcrumbs",
        "contexts",
        "culprit",
        "dateCreated",
        "entries",
        "environment",
        "eventID",
        "eventId",
        "event_id",
        "exception",
        "extra",
        "fingerprint",
        "level",
        "logentry",
        "logs",
        "message",
        "metadata",
        "platform",
        "release",
        "request",
        "sdk",
        "stacktrace",
        "tags",
        "timestamp",
        "title",
        "transaction",
        "type",
        "user",
    }
)


def _merge_sentry_snapshot(
    baseline: dict[str, Any],
    payload: dict[str, Any],
) -> dict[str, Any]:
    event = payload.get("event") if isinstance(payload.get("event"), dict) else None
    if event is None and isinstance(payload.get("data"), dict):
        data = payload["data"]
        if isinstance(data.get("event"), dict):
            event = data["event"]
    if event is None:
        event = payload
    if not event or not (_SENTRY_EVENT_KEYS & event.keys()):
        return baseline

    merged = dict(baseline)
    baseline_frames = merged.get("frames") if isinstance(merged.get("frames"), list) else []
    baseline_exception = merged.get("exception")
    api_exception = _event_exception(event)
    draft = None
    normalized_frames: list[dict[str, Any]] = []
    try:
        draft = parse_payload({"data": {"event": event}})
        normalized_frames = [frame.model_dump() for frame in draft.frames]
    except PayloadParseError:
        draft = None

    frames_need_replacement = _frames_need_replacement(baseline_exception, baseline_frames)
    api_frames_truncated = any(
        "{snip}" in str(frame.get("context_line") or "") for frame in normalized_frames
    )
    frames_replaced = bool(
        normalized_frames
        and (
            not baseline_frames
            or (frames_need_replacement and not api_frames_truncated)
        )
    )
    if frames_replaced:
        merged["frames"] = normalized_frames
    if api_exception is not None and (baseline_exception is None or frames_replaced):
        merged["exception"] = api_exception

    if draft is not None:
        if draft.stack_trace and (frames_replaced or not merged.get("stack_trace")):
            merged["stack_trace"] = draft.stack_trace
        for field in ("exception_type", "error_summary", "trace_id"):
            value = getattr(draft, field)
            if value and (frames_replaced or not merged.get(field)):
                merged[field] = value
        for field in ("environment", "service_name"):
            value = getattr(draft, field)
            if value and value != "unknown" and not merged.get(field):
                merged[field] = value

    request = _event_request(event)
    if request and not merged.get("request"):
        merged["request"] = request
    breadcrumbs = _event_breadcrumbs(event)
    existing_breadcrumbs = merged.get("breadcrumbs")
    if breadcrumbs and (
        not isinstance(existing_breadcrumbs, list)
        or len(breadcrumbs) > len(existing_breadcrumbs)
    ):
        merged["breadcrumbs"] = breadcrumbs
    if event.get("tags"):
        merged["tags"] = _merge_tags(merged.get("tags"), event.get("tags"))
    if event.get("release"):
        merged["release"] = _merge_release(merged.get("release"), event.get("release"))
    title = _text(event.get("title")) or _text(event.get("message"))
    if title and not merged.get("title"):
        merged["title"] = title
    culprit = _text(event.get("culprit"))
    if culprit and not merged.get("culprit"):
        merged["culprit"] = culprit
    api_event_id = (
        _text(event.get("eventID"))
        or _text(event.get("event_id"))
        or _text(event.get("eventId"))
    )
    if api_event_id and not merged.get("event_id"):
        merged["event_id"] = api_event_id

    merged["enriched"] = True
    if merged.get("enrichment_required") and merged.get("frames"):
        merged["enrichment_required"] = False
    return merged
