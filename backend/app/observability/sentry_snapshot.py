"""Sentry webhook snapshot: baseline context captured without outbound calls.

The Sentry Public Integration expects the webhook to answer within one second,
so the webhook handler never calls the Sentry REST API. It stores what the
payload already contains (issue id, event id, organization, region host and
the stack trace when the payload carries one) and the remediation worker
enriches it asynchronously.
"""

from __future__ import annotations

import re
from typing import Any
from urllib.parse import urlparse

_SENTRY_HOSTS = ("sentry.io", "us.sentry.io", "de.sentry.io")
_ORG_URL = re.compile(r"https?://[^/]+/api/0/organizations/([^/]+)/", re.IGNORECASE)
_ISSUE_URL = re.compile(
    r"https?://[^/]+/api/0/(?:organizations/[^/]+/)?issues/([^/]+)",
    re.IGNORECASE,
)


def _as_dict(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _as_list(value: Any) -> list[Any]:
    return value if isinstance(value, list) else []


def _as_str(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


def region_host(value: str | None) -> str | None:
    """Return the Sentry region host of a URL, when it looks like one."""
    if not value:
        return None
    host = (urlparse(value).hostname or "").lower()
    if not host:
        return None
    if host in _SENTRY_HOSTS:
        return host
    return host if ".sentry.io" in host else None


def api_base_for(host: str | None) -> str:
    """API base for a region host; defaults to the US region.

    The base is the region host, not a bare ``/api/0`` URL: a bare base can
    only be a starting point for an explicit resource URL, never a call.
    """
    return f"https://{host or 'sentry.io'}"


def extract_snapshot(
    payload: dict[str, Any],
    *,
    resource: str | None,
    installation_uuid: str | None = None,
    org_slug: str | None = None,
    api_url: str | None = None,
) -> dict[str, Any]:
    """Build the baseline snapshot carried by a Sentry webhook payload."""
    data = _as_dict(payload.get("data"))
    issue = _as_dict(data.get("issue"))
    event = _as_dict(data.get("event")) or _as_dict(data.get("error"))

    snapshot: dict[str, Any] = {
        "resource": resource or "",
        "installation_uuid": installation_uuid or "",
        "org_slug": org_slug or "",
        "issue_id": "",
        "event_id": "",
        "api_base": "",
        "region": "",
        "title": "",
        "culprit": "",
        "release": "",
        "tags": {},
        "request": {},
        "frames": [],
        "enrichment_required": False,
    }

    issue_id = _as_str(issue.get("id")) or _as_str(event.get("issue_id"))
    event_id = _as_str(event.get("event_id")) or _as_str(event.get("id"))
    # Sentry event ids are 32 hex characters, not numbers.
    if event_id and not re.fullmatch(r"[0-9a-fA-F]{32}", event_id):
        event_id = ""
    snapshot["issue_id"] = issue_id
    snapshot["event_id"] = event_id

    urls = [
        _as_str(issue.get("url")),
        _as_str(event.get("issue_url")),
        _as_str(event.get("url")),
        _as_str(issue.get("permalink")),
    ]
    host = None
    resolved_org = org_slug or ""
    for url in urls:
        if not url:
            continue
        host = host or region_host(url)
        match = _ORG_URL.search(url)
        if match and not resolved_org:
            resolved_org = match.group(1)
    host = host or region_host(api_url)
    snapshot["region"] = host or ""
    snapshot["api_base"] = api_base_for(host) if host else ""
    snapshot["org_slug"] = resolved_org
    if not resolved_org:
        for url in urls:
            match = _ORG_URL.search(url)
            if match:
                snapshot["org_slug"] = match.group(1)
                break
    if not snapshot["org_slug"]:
        match = _ISSUE_URL.search(next((u for u in urls if u), ""))
        if match:
            snapshot["org_slug"] = ""

    snapshot["title"] = _as_str(issue.get("title")) or _as_str(event.get("title"))
    snapshot["culprit"] = _as_str(issue.get("culprit")) or _as_str(event.get("culprit"))
    snapshot["release"] = _as_str(
        event.get("release")
    ) or _as_str(_as_dict(event.get("release_info")).get("version"))
    snapshot["tags"] = {
        str(key).lower(): str(value)
        for key, value in _as_dict(event.get("tags")).items()
    }
    snapshot["request"] = {
        "url": _as_str(_as_dict(event.get("request")).get("url")),
        "method": _as_str(_as_dict(event.get("request")).get("method")),
    }
    snapshot["frames"] = _frames_from_event(event)
    # An issue webhook carries no stack trace; the worker enriches it later.
    snapshot["enrichment_required"] = not snapshot["frames"]
    return snapshot


def _frames_from_event(event: dict[str, Any]) -> list[dict[str, Any]]:
    frames: list[dict[str, Any]] = []
    for candidate in reversed(_as_list(_as_dict(event.get("exception")).get("values"))):
        if not isinstance(candidate, dict):
            continue
        raw_frames = _as_list(_as_dict(candidate.get("stacktrace")).get("frames"))
        for frame in raw_frames:
            if not isinstance(frame, dict):
                continue
            frames.append(
                {
                    "filename": _as_str(frame.get("filename")) or "<unknown>",
                    "function": _as_str(frame.get("function")) or "<module>",
                    "lineno": frame.get("lineno") if isinstance(frame.get("lineno"), int) else 0,
                    "in_app": bool(frame.get("in_app")),
                    "context_line": _as_str(frame.get("context_line")),
                }
            )
        if frames:
            break
    if frames:
        return frames
    for entry in _as_list(event.get("entries")):
        if not isinstance(entry, dict) or entry.get("type") != "exception":
            continue
        for candidate in _as_list(_as_dict(entry.get("data")).get("values")):
            if not isinstance(candidate, dict):
                continue
            for frame in _as_list(_as_dict(candidate.get("stacktrace")).get("frames")):
                if not isinstance(frame, dict):
                    continue
                frames.append(
                    {
                        "filename": _as_str(frame.get("filename")) or "<unknown>",
                        "function": _as_str(frame.get("function")) or "<module>",
                        "lineno": frame.get("lineno")
                        if isinstance(frame.get("lineno"), int)
                        else 0,
                        "in_app": bool(frame.get("in_app")),
                        "context_line": _as_str(frame.get("context_line")),
                    }
                )
            if frames:
                break
    return frames


def is_truncated(frame: dict[str, Any]) -> bool:
    """A frame whose context was clipped by Sentry and needs the API copy."""
    context = frame.get("context_line")
    if isinstance(context, str) and "{snip}" in context:
        return True
    return not frame.get("context_line")


def merge_api_event(snapshot: dict[str, Any], api_event: dict[str, Any]) -> dict[str, Any]:
    """Merge API data into the snapshot without downgrading the baseline."""
    merged = dict(snapshot)
    api_frames = _frames_from_event(api_event)
    if api_frames:
        baseline_frames = list(snapshot.get("frames") or [])
        for index, frame in enumerate(api_frames):
            if index < len(baseline_frames) and not is_truncated(baseline_frames[index]):
                continue
            if index < len(baseline_frames):
                baseline_frames[index] = frame
            else:
                baseline_frames.append(frame)
        merged["frames"] = baseline_frames
    tags = {**snapshot.get("tags", {}), **_as_dict(api_event.get("tags"))}
    merged["tags"] = {str(key).lower(): str(value) for key, value in tags.items()}
    request = dict(snapshot.get("request") or {})
    api_request = _as_dict(api_event.get("request"))
    for key in ("url", "method"):
        if not request.get(key) and api_request.get(key):
            request[key] = api_request.get(key)
    merged["request"] = request
    release = _as_str(api_event.get("release"))
    if release:
        merged["release"] = release
    title = _as_str(api_event.get("title"))
    if title:
        merged["title"] = title
    culprit = _as_str(api_event.get("culprit"))
    if culprit:
        merged["culprit"] = culprit
    breadcrumbs = _as_list(api_event.get("entries"))
    merged["breadcrumbs"] = [
        entry
        for entry in breadcrumbs
        if isinstance(entry, dict) and entry.get("type") == "breadcrumbs"
    ]
    merged["enrichment_required"] = not merged.get("frames")
    return merged


def build_event_url(
    api_base: str,
    *,
    org_slug: str,
    issue_id: str,
    event_id: str | None,
) -> str:
    """URL of the triggering event, or of the latest event as a fallback."""
    base = api_base.rstrip("/")
    target = event_id or "latest"
    if base.endswith("/api/0"):
        return (
            f"{base}/organizations/{org_slug}/issues/{issue_id}"
            f"/events/{target}/?collapse=adjacentEvents"
        )
    return (
        f"{base}/api/0/organizations/{org_slug}/issues/{issue_id}"
        f"/events/{target}/?collapse=adjacentEvents"
    )