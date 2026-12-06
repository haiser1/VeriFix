from __future__ import annotations

import hmac
import json
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.responses import JSONResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings
from app.db import get_db_session
from app.ingestion.parsers import PayloadParseError
from app.ingestion.service import process_ingest
from app.schemas import IngestResponse

router = APIRouter(prefix="/webhooks", tags=["webhooks"])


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
) -> JSONResponse:
    settings: Settings = request.app.state.settings

    if settings.webhook_api_key:
        provided = request.headers.get("x-api-key", "")
        if not hmac.compare_digest(provided, settings.webhook_api_key):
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
