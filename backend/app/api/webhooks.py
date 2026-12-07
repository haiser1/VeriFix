from __future__ import annotations

import hmac
import json
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request, status
from fastapi.responses import JSONResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings
from app.core.config_resolver import (
    ConfigResolutionError,
    ResolvedProjectConfig,
    resolve_project_config,
)
from app.db import get_db_session
from app.ingestion.parsers import PayloadParseError
from app.ingestion.service import process_ingest
from app.schemas import IngestResponse

router = APIRouter(prefix="/webhooks", tags=["webhooks"])


def verify_webhook_secret(provided: str, config: ResolvedProjectConfig) -> bool:
    """Constant-time webhook verification using the resolved hybrid secret."""
    if not config.webhook_secret:
        return True
    return hmac.compare_digest(provided, config.webhook_secret)


@router.post(
    "/ingest",
    status_code=status.HTTP_202_ACCEPTED,
    response_model=IngestResponse,
    responses={200: {"model": IngestResponse}},
)
async def ingest_webhook(
    request: Request,
    payload: dict[str, Any],
    session: Annotated[AsyncSession, Depends(get_db_session)],
    repo_url: Annotated[str | None, Query()] = None,
    x_verifix_repo: Annotated[
        str | None, Header(alias="X-Verifix-Repo")
    ] = None,
) -> JSONResponse:
    settings: Settings = request.app.state.settings

    try:
        project_config = await resolve_project_config(
            session, x_verifix_repo or repo_url, settings
        )
    except ConfigResolutionError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=str(exc),
        ) from exc

    provided = request.headers.get("x-api-key", "")
    if not verify_webhook_secret(provided, project_config):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid webhook API key",
        )

    encoded = json.dumps(payload, separators=(",", ":")).encode("utf-8")
    if len(encoded) > settings.max_payload_bytes:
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
        raise HTTPException(
            status_code=422,
            detail=str(exc),
        ) from exc

    body = IngestResponse(
        status=outcome.status,
        incident_id=outcome.incident_id,
        fingerprint=outcome.fingerprint,
        occurrence_count=outcome.occurrence_count,
    )
    http_status = (
        status.HTTP_202_ACCEPTED if outcome.status == "accepted" else status.HTTP_200_OK
    )
    return JSONResponse(status_code=http_status, content=body.model_dump())
