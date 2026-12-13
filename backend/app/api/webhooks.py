from __future__ import annotations

import hashlib
import hmac
import json
import logging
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
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings
from app.core.config_resolver import (
    ConfigResolutionError,
    ResolvedProjectConfig,
    resolve_project_config,
)
from app.core.logging_config import request_log_fields, safe_error, safe_repo_slug
from app.db import get_db_session
from app.ingestion.parsers import PayloadParseError
from app.ingestion.service import process_ingest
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


@router.post(
    "/ingest",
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

    try:
        project_config = await resolve_project_config(
            session,
            repo_url=resolved_repo,
            settings=settings,
            service_name=resolved_service,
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
            status_code=422,
            detail=str(exc),
        ) from exc

    raw_body = await request.body()
    provided_key = request.headers.get("x-api-key", "")
    provided_sig = (
        request.headers.get("sentry-hook-signature")
        or request.headers.get("x-verifix-signature")
        or request.headers.get("x-hub-signature-256")
        or ""
    )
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
                run_id = await service.enqueue(outcome.incident_id)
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
                if run_id is not None:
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
