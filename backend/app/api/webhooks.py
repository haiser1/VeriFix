from __future__ import annotations

import hashlib
import hmac
import json
import logging
import re
from typing import Annotated, Any
from urllib.parse import urlsplit

from fastapi import (
    APIRouter,
    BackgroundTasks,
    Depends,
    Header,
    HTTPException,
    Query,
    Request,
    status,
)
from fastapi.responses import JSONResponse
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.config import Settings
from app.core.config_resolver import (
    ConfigResolutionError,
    ResolvedProjectConfig,
    resolve_project_config,
    resolve_project_record,
)
from app.core.logging_config import request_log_fields, safe_error, safe_repo_slug
from app.db import get_db_session
from app.ingestion.parsers import PayloadParseError
from app.ingestion.service import process_ingest
from app.models import ObservabilityIntegration, Project
from app.orchestrator.service import enqueue_remediation_run
from app.schemas import IngestResponse

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/webhooks", tags=["webhooks"])


def _extract_service_name(payload: dict[str, Any]) -> str | None:
    """Best-effort extraction of service_name from Sentry/OTLP/custom payloads."""
    for key in ("service_name", "service", "project"):
        val = payload.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip()

    data = payload.get("data")
    if isinstance(data, dict):
        event = data.get("event")
        if isinstance(event, dict):
            for key in ("project", "server_name"):
                val = event.get(key)
                if isinstance(val, str) and val.strip():
                    return val.strip()
            tags = event.get("tags")
            if isinstance(tags, list):
                for item in tags:
                    if (
                        isinstance(item, (list, tuple))
                        and len(item) == 2
                        and item[0] == "service"
                        and isinstance(item[1], str)
                        and item[1].strip()
                    ):
                        return item[1].strip()

    resource = payload.get("resource")
    if isinstance(resource, dict):
        attrs = resource.get("attributes")
        if isinstance(attrs, dict):
            val = attrs.get("service.name")
            if isinstance(val, str) and val.strip():
                return val.strip()
    return None


def _payload_keys(payload: dict[str, Any]) -> list[str]:
    return sorted(str(key)[:100] for key in payload)[:20]


def _extract_installation_uuid(payload: dict[str, Any]) -> str | None:
    """Read the Sentry Public Integration installation uuid from the payload."""
    installation = payload.get("installation")
    if isinstance(installation, dict):
        uuid_value = installation.get("uuid")
        if isinstance(uuid_value, str) and uuid_value.strip():
            return uuid_value.strip()
    return None


def _extract_sentry_project_slug(payload: dict[str, Any]) -> str | None:
    """Read the Sentry project slug from issue, event or error payloads."""
    data = payload.get("data")
    data_dict = data if isinstance(data, dict) else {}
    for key in ("issue", "event", "error"):
        source = data_dict.get(key)
        if not isinstance(source, dict):
            continue
        project = source.get("project")
        if isinstance(project, dict):
            slug = _as_text(project.get("slug"))
            if slug:
                return slug
        elif isinstance(project, str) and project.strip().isdigit() is False:
            slug = _as_text(project)
            if slug:
                return slug
        for key in ("project_slug", "project_name"):
            slug = _as_text(source.get(key))
            if slug:
                return slug
    return None


_DEFAULT_SENTRY_API_BASE = "https://sentry.io/api/0"
_SENTRY_REGION_HOSTS = frozenset({"sentry.io", "us.sentry.io", "de.sentry.io"})
_ISSUE_URL_RE = re.compile(r"/issues/([^/?#]+)")
_EVENT_URL_RE = re.compile(r"/events/([^/?#]+)")
_ORG_URL_RE = re.compile(r"/organizations/([^/?#]+)")
_PROJECT_URL_RE = re.compile(r"/projects/([^/?#]+)/")


def _as_text(value: Any) -> str | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, (str, int)):
        text = str(value).strip()
        return text or None
    return None


def _as_dict(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _as_list(value: Any) -> list[Any]:
    return value if isinstance(value, list) else []


def _sentry_urls(payload: dict[str, Any]) -> list[str]:
    data = _as_dict(payload.get("data"))
    urls: list[str] = []
    for key in ("issue", "event", "error"):
        source = _as_dict(data.get(key))
        for url_key in ("url", "issue_url", "issueUrl", "permalink", "event_url"):
            url = _as_text(source.get(url_key))
            if url:
                urls.append(url)
    return urls


def _sentry_api_base_from_url(value: str) -> str | None:
    parsed = urlsplit(value if "://" in value else f"https://{value}")
    host = (parsed.hostname or "").lower()
    if parsed.scheme not in {"http", "https"} or host not in _SENTRY_REGION_HOSTS:
        return None
    return f"https://{host}/api/0"


def _normalize_sentry_api_base(value: str | None) -> str | None:
    raw = _as_text(value)
    if not raw:
        return None
    parsed = urlsplit(raw if "://" in raw else f"https://{raw}")
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        return None
    path = parsed.path.rstrip("/")
    if not path.endswith("/api/0"):
        path = "/api/0"
    return f"{parsed.scheme}://{parsed.netloc}{path}"


def _sentry_api_base(
    payload: dict[str, Any],
    integration: ObservabilityIntegration,
) -> str:
    for url in _sentry_urls(payload):
        base = _sentry_api_base_from_url(url)
        if base:
            return base
    return (
        _normalize_sentry_api_base(getattr(integration, "api_url", None))
        or _DEFAULT_SENTRY_API_BASE
    )


def _sentry_org_slug(
    payload: dict[str, Any],
    integration: ObservabilityIntegration,
) -> str | None:
    candidates: list[Any] = [getattr(integration, "org_slug", None)]
    data = _as_dict(payload.get("data"))
    for container in (data.get("installation"), payload.get("installation")):
        organization = _as_dict(_as_dict(container).get("organization"))
        candidates.append(organization.get("slug"))
    for key in ("issue", "event", "error"):
        source = _as_dict(data.get(key))
        project = _as_dict(source.get("project"))
        candidates.append(_as_dict(project.get("organization")).get("slug"))
    for candidate in candidates:
        slug = _as_text(candidate)
        if slug:
            return slug
    for url in _sentry_urls(payload):
        path = urlsplit(url).path
        match = _ORG_URL_RE.search(path) or _PROJECT_URL_RE.search(path)
        if match:
            slug = _as_text(match.group(1))
            if slug:
                return slug
    return None


def _sentry_resource(payload: dict[str, Any], resource: str | None) -> str | None:
    normalized = (resource or "").strip().lower()
    if normalized in {"issue", "event_alert", "error"}:
        return normalized
    data = _as_dict(payload.get("data"))
    if isinstance(data.get("event"), dict):
        return "event_alert"
    if isinstance(data.get("error"), dict):
        return "error"
    if isinstance(data.get("issue"), dict):
        return "issue"
    return None


def _sentry_ids(payload: dict[str, Any], resource: str | None) -> tuple[str | None, str | None]:
    data = _as_dict(payload.get("data"))
    issue = _as_dict(data.get("issue"))
    source = _as_dict(data.get("error")) if resource == "error" else _as_dict(data.get("event"))
    if not source:
        source = _as_dict(data.get("event")) or _as_dict(data.get("error"))

    issue_id = (
        _as_text(issue.get("id"))
        or _as_text(source.get("issue_id"))
        or _as_text(source.get("issueId"))
        or _as_text(_as_dict(source.get("issue")).get("id"))
    )
    event_id = (
        _as_text(source.get("event_id"))
        or _as_text(source.get("eventID"))
        or _as_text(source.get("eventId"))
    )
    for url in _sentry_urls(payload):
        if issue_id is None:
            match = _ISSUE_URL_RE.search(url)
            if match:
                issue_id = match.group(1)
        if event_id is None:
            match = _EVENT_URL_RE.search(url)
            if match:
                event_id = match.group(1)
    return issue_id, event_id


def _sentry_context_frames(
    event: dict[str, Any],
) -> tuple[dict[str, Any] | None, list[dict[str, Any]]]:
    exception = _as_dict(event.get("exception"))
    values = _as_list(exception.get("values"))
    if not values:
        for entry in _as_list(event.get("entries")):
            entry_dict = _as_dict(entry)
            if entry_dict.get("type") != "exception":
                continue
            values = _as_list(_as_dict(entry_dict.get("data")).get("values"))
            if values:
                exception = {"values": values}
            break

    raw_frames: list[dict[str, Any]] = []
    for value in reversed(values):
        stacktrace = _as_dict(_as_dict(value).get("stacktrace"))
        candidate = _as_list(stacktrace.get("frames"))
        if candidate:
            raw_frames = [frame for frame in candidate if isinstance(frame, dict)]
            break
    if not raw_frames:
        raw_frames = [
            frame
            for frame in _as_list(_as_dict(event.get("stacktrace")).get("frames"))
            if isinstance(frame, dict)
        ]

    frames: list[dict[str, Any]] = []
    for raw in raw_frames:
        filename = (
            _as_text(raw.get("filename"))
            or _as_text(raw.get("abs_path"))
            or _as_text(raw.get("absPath"))
            or _as_text(raw.get("module"))
            or "<unknown>"
        )
        lineno_raw = raw.get("lineno") if raw.get("lineno") is not None else raw.get("lineNo")
        lineno = lineno_raw if isinstance(lineno_raw, int) else None
        in_app_raw = raw.get("in_app") if raw.get("in_app") is not None else raw.get("inApp")
        context_line = _as_text(raw.get("context_line")) or _as_text(raw.get("contextLine"))
        if not context_line:
            for entry in _as_list(raw.get("context")):
                if (
                    isinstance(entry, (list, tuple))
                    and len(entry) >= 2
                    and (lineno is None or entry[0] == lineno)
                ):
                    context_line = _as_text(entry[1])
                    break
        frames.append(
            {
                "filename": filename,
                "function": _as_text(raw.get("function")) or "<module>",
                "lineno": lineno,
                "in_app": bool(in_app_raw) if in_app_raw is not None else True,
                "context_line": context_line,
            }
        )
    return (exception or None), frames


def _sentry_request(event: dict[str, Any]) -> dict[str, Any] | None:
    request = _as_dict(event.get("request"))
    if request:
        return request
    for entry in _as_list(event.get("entries")):
        entry_dict = _as_dict(entry)
        if entry_dict.get("type") == "request":
            data = _as_dict(entry_dict.get("data"))
            if data:
                return data
    return None


def _sentry_breadcrumbs(event: dict[str, Any]) -> list[dict[str, Any]]:
    raw = event.get("breadcrumbs")
    values = _as_list(_as_dict(raw).get("values")) if isinstance(raw, dict) else _as_list(raw)
    if values:
        return [item for item in values if isinstance(item, dict)]
    for entry in _as_list(event.get("entries")):
        entry_dict = _as_dict(entry)
        if entry_dict.get("type") != "breadcrumbs":
            continue
        data = entry_dict.get("data")
        values = (
            _as_list(_as_dict(data).get("values"))
            if isinstance(data, dict)
            else _as_list(data)
        )
        if values:
            return [item for item in values if isinstance(item, dict)]
    return []


def _sentry_snapshot(
    payload: dict[str, Any],
    resource: str | None,
    integration: ObservabilityIntegration,
) -> dict[str, Any]:
    data = _as_dict(payload.get("data"))
    source = _as_dict(data.get("error")) if resource == "error" else _as_dict(data.get("event"))
    if not source:
        source = _as_dict(data.get("event")) or _as_dict(data.get("error"))
    issue = _as_dict(data.get("issue"))
    exception, frames = _sentry_context_frames(source)
    issue_id, event_id = _sentry_ids(payload, resource)
    api_base = _sentry_api_base(payload, integration)
    api_host = (urlsplit(api_base).hostname or "").lower()
    region = api_host.split(".")[0] if api_host.endswith(".sentry.io") else api_host

    snapshot: dict[str, Any] = {
        "resource": resource,
        "installation_uuid": _extract_installation_uuid(payload),
        "org_slug": _sentry_org_slug(payload, integration),
        "issue_id": issue_id,
        "event_id": event_id,
        "api_base": api_base,
        "api_host": api_host,
        "region": region,
        "enrichment_required": resource == "issue",
        "frames": frames,
    }
    optional = {
        "exception": exception,
        "request": _sentry_request(source),
        "tags": source.get("tags") or issue.get("tags"),
        "title": _as_text(source.get("title"))
        or _as_text(source.get("message"))
        or _as_text(issue.get("title")),
        "culprit": _as_text(source.get("culprit")) or _as_text(issue.get("culprit")),
        "release": source.get("release") or issue.get("release"),
        "breadcrumbs": _sentry_breadcrumbs(source),
    }
    for key, value in optional.items():
        if value not in (None, "", [], {}):
            snapshot[key] = value
    return snapshot


def _sentry_issue_event(issue: dict[str, Any], issue_id: str) -> dict[str, Any]:
    title = _as_text(issue.get("title")) or ""
    metadata = _as_dict(issue.get("metadata"))
    exception_type = _as_text(metadata.get("type")) or _as_text(issue.get("type")) or ""
    exception_value = _as_text(metadata.get("value")) or ""
    if not exception_type and ":" in title:
        prefix, _, suffix = title.partition(":")
        if prefix.strip():
            exception_type = prefix.strip()
            exception_value = exception_value or suffix.strip()
    if not exception_type and title and " " not in title:
        exception_type = title
    if not exception_type:
        exception_type = "Error"
    summary = title or exception_value or f"Sentry issue {issue_id}"
    event: dict[str, Any] = {
        "message": summary,
        "metadata": {"type": exception_type, "value": exception_value or summary},
    }
    for key in (
        "culprit",
        "platform",
        "level",
        "environment",
        "release",
        "tags",
        "logger",
        "transaction",
        "timestamp",
    ):
        if issue.get(key) not in (None, "", [], {}):
            event[key] = issue[key]
    occurred_at = issue.get("lastSeen") or issue.get("firstSeen")
    if "timestamp" not in event and occurred_at:
        event["dateCreated"] = occurred_at
    return event


def verify_sentry_app_signature(
    raw_body: bytes,
    provided_signature: str,
    client_secret: str,
) -> bool:
    """Verify the Sentry-Hook-Signature HMAC-SHA256 of a Public Integration hook."""
    if not client_secret or not provided_signature:
        return False
    signature = provided_signature.removeprefix("sha256=").strip()
    expected = hmac.new(client_secret.encode("utf-8"), raw_body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(signature.lower(), expected.lower())


async def _resolve_tenant_project(
    session: AsyncSession,
    payload: dict[str, Any],
    raw_body: bytes,
    provided_signature: str,
    settings: Settings,
) -> tuple[Project | None, str | None, ObservabilityIntegration | None]:
    """Route a Public Integration payload to the tenant that installed Sentry.

    Returns the matched project, the resolved service name and the Sentry
    integration. ``(None, None, None)`` means the payload is not a Public
    Integration payload and the legacy manual path must handle it.
    """
    installation_uuid = _extract_installation_uuid(payload)
    if not installation_uuid:
        return None, None, None

    if not verify_sentry_app_signature(
        raw_body,
        provided_signature,
        settings.sentry_client_secret,
    ):
        logger.warning(
            "webhook.sentry_signature_failed",
            extra={
                "event": "webhook.sentry_signature_failed",
                "has_signature": bool(provided_signature),
                "secret_configured": bool(settings.sentry_client_secret),
            },
        )
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid Sentry webhook signature",
        )

    integration = await session.scalar(
        select(ObservabilityIntegration).where(
            ObservabilityIntegration.installation_uuid == installation_uuid
        )
    )
    if integration is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Unknown Sentry installation",
        )

    project_slug = _extract_sentry_project_slug(payload)
    data = payload.get("data")
    data_dict = data if isinstance(data, dict) else {}
    if not project_slug and not any(k in data_dict for k in ("issue", "event", "error")):
        return None, None, integration
    project: Project | None = None
    if project_slug:
        project = await session.scalar(
            select(Project)
            .where(
                Project.workspace_id == integration.workspace_id,
                Project.sentry_project_slug == project_slug,
                Project.is_active.is_(True),
            )
            .options(
                selectinload(Project.vcs_integration),
                selectinload(Project.observability_integration),
                selectinload(Project.llm_integration),
                selectinload(Project.notification_integration),
                selectinload(Project.sandbox_profile),
            )
        )
    if project is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="No project is linked to this Sentry installation",
        )
    if (
        project.observability_integration_id is not None
        and project.observability_integration_id != integration.id
    ):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="No project is linked to this Sentry installation",
        )
    return project, project.service_name, integration


def verify_webhook_secret(
    provided_api_key: str,
    config: ResolvedProjectConfig,
    *,
    raw_body: bytes = b"",
    provided_signature: str = "",
) -> bool:
    """Constant-time webhook verification via HMAC signature or X-API-Key."""
    secret = config.observability.webhook_secret
    if not secret:
        return True

    if provided_signature:
        sig = provided_signature.removeprefix("sha256=").strip()
        expected = hmac.new(secret.encode("utf-8"), raw_body, hashlib.sha256).hexdigest()
        return hmac.compare_digest(sig.lower(), expected.lower())

    if provided_api_key:
        return hmac.compare_digest(provided_api_key, secret)

    return False


async def _prepare_tenant_payload(
    session: AsyncSession,
    payload: dict[str, Any],
    resource: str | None,
    integration: ObservabilityIntegration,
) -> dict[str, Any] | None:
    """Return the Sentry event payload to ingest, or None for non-error hooks.

    The handler only normalizes the webhook body. Sentry REST enrichment is
    performed later by the remediation worker so the webhook responds quickly.
    """
    del session
    data = payload.get("data")
    data_dict = data if isinstance(data, dict) else {}
    normalized_resource = _sentry_resource(payload, resource)
    snapshot = _sentry_snapshot(payload, normalized_resource, integration)
    if isinstance(data_dict.get("event"), dict):
        return {**payload, "sentry_snapshot": snapshot}
    error = data_dict.get("error")
    if isinstance(error, dict):
        return {"data": {"event": error}, "sentry_snapshot": snapshot}
    issue = data_dict.get("issue")
    if isinstance(issue, dict):
        if str(payload.get("action") or "created") != "created":
            return None
        issue_id = _as_text(issue.get("id"))
        if not issue_id:
            raise PayloadParseError("Sentry issue webhook is missing the issue id")
        return {
            "data": {"event": _sentry_issue_event(issue, issue_id)},
            "sentry_snapshot": snapshot,
        }
    if normalized_resource == "event_alert":
        raise PayloadParseError("Sentry event alert webhook is missing the event payload")
    return None


@router.post(
    "/ingest",
    status_code=status.HTTP_202_ACCEPTED,
    response_model=IngestResponse,
    responses={200: {"model": IngestResponse}},
)
@router.post(
    "/sentry",
    status_code=status.HTTP_202_ACCEPTED,
    response_model=IngestResponse,
    responses={200: {"model": IngestResponse}},
)
async def ingest_webhook(
    request: Request,
    payload: dict[str, Any],
    background_tasks: BackgroundTasks,
    session: Annotated[AsyncSession, Depends(get_db_session)],
    repo_url: Annotated[str | None, Query()] = None,
    service_name: Annotated[str | None, Query()] = None,
    x_verifix_repo: Annotated[str | None, Header(alias="X-Verifix-Repo")] = None,
    x_verifix_service: Annotated[str | None, Header(alias="X-Verifix-Service")] = None,
    sentry_hook_resource: Annotated[str | None, Header(alias="Sentry-Hook-Resource")] = None,
) -> JSONResponse:
    settings: Settings = request.app.state.settings
    resolved_repo = x_verifix_repo or repo_url
    resolved_service = x_verifix_service or service_name or _extract_service_name(payload)
    webhook_fields = {
        **request_log_fields(request),
        "repo": safe_repo_slug(resolved_repo),
        "service": resolved_service[:128] if resolved_service else None,
        "payload_keys": _payload_keys(payload),
        "content_length": request.headers.get("content-length"),
        "has_api_key": bool(request.headers.get("x-api-key")),
        "has_signature": bool(
            request.headers.get("sentry-hook-signature")
            or request.headers.get("x-verifix-signature")
            or request.headers.get("x-hub-signature-256")
        ),
    }
    logger.info("webhook.received", extra={"event": "webhook.received", **webhook_fields})

    raw_body = await request.body()
    provided_key = request.headers.get("x-api-key", "")
    provided_sig = (
        request.headers.get("sentry-hook-signature")
        or request.headers.get("x-verifix-signature")
        or request.headers.get("x-hub-signature-256")
        or ""
    )

    project, tenant_service, integration = await _resolve_tenant_project(
        session,
        payload,
        raw_body,
        provided_sig,
        settings,
    )
    if integration is not None:
        try:
            tenant_payload = await _prepare_tenant_payload(
                session, payload, sentry_hook_resource, integration
            )
        except PayloadParseError as exc:
            logger.warning(
                "webhook.payload_invalid",
                extra={
                    "event": "webhook.payload_invalid",
                    **webhook_fields,
                    "error": safe_error(exc),
                },
            )
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail=str(exc),
            ) from exc
        if tenant_payload is None:
            logger.info(
                "webhook.ignored",
                extra={"event": "webhook.ignored", **webhook_fields},
            )
            return JSONResponse(status_code=status.HTTP_200_OK, content={"status": "ignored"})
        payload = tenant_payload
        if project is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="No project is linked to this Sentry installation",
            )

    if project is not None:
        resolved_repo = project.repo_url
        resolved_service = tenant_service or resolved_service
        try:
            project_config = await resolve_project_record(
                project,
                settings,
                db=session,
                redis=request.app.state.redis,
                refresh_sentry_tokens=False,
            )
        except ConfigResolutionError as exc:
            logger.warning(
                "webhook.config_resolution_failed",
                extra={
                    "event": "webhook.config_resolution_failed",
                    **webhook_fields,
                    "error": safe_error(exc),
                },
            )
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail=str(exc),
            ) from exc
    else:
        try:
            project_config = await resolve_project_config(
                session,
                repo_url=resolved_repo,
                settings=settings,
                service_name=resolved_service,
                redis=request.app.state.redis,
                refresh_sentry_tokens=False,
            )
        except ConfigResolutionError as exc:
            logger.warning(
                "webhook.config_resolution_failed",
                extra={
                    "event": "webhook.config_resolution_failed",
                    **webhook_fields,
                    "error": safe_error(exc),
                },
            )
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail=str(exc),
            ) from exc

    if not verify_webhook_secret(
        provided_key,
        project_config,
        raw_body=raw_body,
        provided_signature=provided_sig,
    ):
        logger.warning(
            "webhook.auth_failed",
            extra={"event": "webhook.auth_failed", **webhook_fields},
        )
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid webhook API key or signature",
        )

    encoded = json.dumps(payload, separators=(",", ":")).encode("utf-8")
    if len(encoded) > settings.max_payload_bytes:
        logger.warning(
            "webhook.payload_too_large",
            extra={
                "event": "webhook.payload_too_large",
                **webhook_fields,
                "payload_bytes": len(encoded),
                "max_payload_bytes": settings.max_payload_bytes,
            },
        )
        raise HTTPException(
            status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
            detail="Webhook payload exceeds size limit",
        )

    try:
        outcome = await process_ingest(
            session=session,
            redis=request.app.state.redis,
            settings=settings,
            payload=payload,
            project_config=project_config,
        )
    except PayloadParseError as exc:
        logger.warning(
            "webhook.payload_invalid",
            extra={
                "event": "webhook.payload_invalid",
                **webhook_fields,
                "error": safe_error(exc),
            },
        )
        raise HTTPException(
            status_code=422,
            detail=str(exc),
        ) from exc

    logger.info(
        "webhook.ingested",
        extra={
            "event": "webhook.ingested",
            **webhook_fields,
            "status": outcome.status,
            "incident_id": outcome.incident_id,
            "fingerprint": outcome.fingerprint,
            "occurrence_count": outcome.occurrence_count,
        },
    )

    # Duplicates only bump occurrence_count; auto-remediate new incidents only.
    if project_config.auto_remediate and outcome.status == "accepted":
        service = getattr(request.app.state, "remediation_service", None)
        if service is not None:
            try:
                run_id, created = await enqueue_remediation_run(service, outcome.incident_id)
            except Exception as exc:  # noqa: BLE001 - ingestion already persisted
                logger.exception(
                    "webhook.auto_remediation_failed",
                    extra={
                        "event": "webhook.auto_remediation_failed",
                        **webhook_fields,
                        "incident_id": outcome.incident_id,
                        "error": safe_error(exc),
                    },
                )
            else:
                if run_id is not None and created:
                    logger.info(
                        "webhook.remediation_queued",
                        extra={
                            "event": "webhook.remediation_queued",
                            **webhook_fields,
                            "incident_id": outcome.incident_id,
                            "run_id": run_id,
                        },
                    )
                    background_tasks.add_task(service.run, outcome.incident_id, run_id)
                elif run_id is not None:
                    logger.info(
                        "webhook.remediation_already_active",
                        extra={
                            "event": "webhook.remediation_already_active",
                            **webhook_fields,
                            "incident_id": outcome.incident_id,
                            "run_id": run_id,
                        },
                    )
                else:
                    logger.info(
                        "webhook.remediation_not_queued",
                        extra={
                            "event": "webhook.remediation_not_queued",
                            **webhook_fields,
                            "incident_id": outcome.incident_id,
                            "reason": "enqueue_returned_none",
                        },
                    )

    body = IngestResponse(
        status=outcome.status,
        incident_id=outcome.incident_id,
        fingerprint=outcome.fingerprint,
        occurrence_count=outcome.occurrence_count,
    )
    http_status = status.HTTP_202_ACCEPTED if outcome.status == "accepted" else status.HTTP_200_OK
    return JSONResponse(status_code=http_status, content=body.model_dump())
