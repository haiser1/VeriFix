from __future__ import annotations

import hashlib
import hmac
import json
import logging
import re
from typing import Annotated, Any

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
from app.observability.sentry_snapshot import extract_snapshot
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


_SENTRY_PROJECT_URL = re.compile(r"/projects/([^/]+)/([^/]+)(?:/|$)")


def _extract_sentry_project_slug(payload: dict[str, Any]) -> str | None:
    """Read the Sentry project slug from the payload.

    Issue webhooks carry ``data.issue.project.slug``; event alert and error
    webhooks only carry it in the resource URL
    (``/api/0/projects/<org>/<project>/events/<id>/``).
    """
    data = payload.get("data")
    if not isinstance(data, dict):
        return None
    for key in ("issue", "event", "error"):
        resource = data.get(key)
        if not isinstance(resource, dict):
            continue
        project = resource.get("project")
        if isinstance(project, dict):
            slug = project.get("slug")
            if isinstance(slug, str) and slug.strip():
                return slug.strip()
        for url_key in ("url", "web_url", "permalink", "issue_url"):
            url = resource.get(url_key)
            if isinstance(url, str):
                match = _SENTRY_PROJECT_URL.search(url)
                if match:
                    return match.group(2)
    return None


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
    payload: dict[str, Any],
    resource: str | None,
    integration: ObservabilityIntegration,
) -> tuple[dict[str, Any] | None, dict[str, Any]]:
    """Return the payload to ingest and the Sentry snapshot to store.

    Sentry expects the webhook to answer within a second, so no outbound
    Sentry REST call happens here. The snapshot keeps the identifiers and the
    stack trace the payload already carries; the remediation worker enriches
    the rest asynchronously.
    """
    data = payload.get("data")
    data_dict = data if isinstance(data, dict) else {}
    if isinstance(data_dict.get("event"), dict):
        event_payload = payload
    else:
        error = data_dict.get("error")
        issue = data_dict.get("issue")
        if isinstance(error, dict):
            event_payload = {"data": {"event": error}}
        elif isinstance(issue, dict):
            if str(payload.get("action") or "created") != "created":
                return None, {}
            issue_id = issue.get("id")
            if not isinstance(issue_id, (str, int)) or not str(issue_id).strip():
                raise PayloadParseError("Sentry issue webhook is missing the issue id")
            event_payload = {"data": {"event": _issue_event(issue)}}
        elif resource == "event_alert":
            raise PayloadParseError("Sentry event alert webhook is missing the event payload")
        else:
            return None, {}

    snapshot = extract_snapshot(
        payload,
        resource=resource,
        installation_uuid=integration.installation_uuid,
        org_slug=integration.org_slug,
        api_url=integration.api_url,
    )
    return event_payload, snapshot


def _issue_event(issue: dict[str, Any]) -> dict[str, Any]:
    """Minimal event built from issue metadata (issue webhooks carry no stack)."""
    raw_metadata = issue.get("metadata")
    metadata: dict[str, Any] = raw_metadata if isinstance(raw_metadata, dict) else {}
    title = issue.get("title") if isinstance(issue.get("title"), str) else ""
    return {
        "event_id": "",
        "issue_id": issue.get("id"),
        "title": title,
        "culprit": issue.get("culprit") if isinstance(issue.get("culprit"), str) else "",
        "metadata": {
            "type": metadata.get("type") or "Error",
            "value": metadata.get("value") or title,
        },
        "exception": {
            "values": [
                {
                    "type": metadata.get("type") or "Error",
                    "value": metadata.get("value") or title,
                }
            ]
        },
        "tags": {},
    }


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
            tenant_payload, sentry_snapshot = await _prepare_tenant_payload(
                payload, sentry_hook_resource, integration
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
    else:
        sentry_snapshot = {}
    if project is not None:
        resolved_repo = project.repo_url
        resolved_service = tenant_service or resolved_service
        try:
            project_config = await resolve_project_record(
                project,
                settings,
                db=session,
                redis=request.app.state.redis,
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
            sentry_snapshot=sentry_snapshot or None,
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
