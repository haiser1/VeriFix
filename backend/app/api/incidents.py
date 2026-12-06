from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import get_db_session
from app.models import Incident
from app.schemas import IncidentListResponse, IncidentRead

router = APIRouter(prefix="/incidents", tags=["incidents"])


@router.get("", response_model=IncidentListResponse)
async def list_incidents(
    session: Annotated[AsyncSession, Depends(get_db_session)],
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> IncidentListResponse:
    total = await session.scalar(select(func.count()).select_from(Incident))
    result = await session.execute(
        select(Incident)
        .order_by(Incident.last_seen_at.desc())
        .limit(limit)
        .offset(offset)
    )
    incidents = [IncidentRead.model_validate(item) for item in result.scalars()]
    return IncidentListResponse(items=incidents, total=int(total or 0))


@router.get("/{incident_id}", response_model=IncidentRead)
async def get_incident(
    incident_id: str,
    session: Annotated[AsyncSession, Depends(get_db_session)],
) -> IncidentRead:
    result = await session.execute(
        select(Incident).where(Incident.incident_id == incident_id)
    )
    incident = result.scalar_one_or_none()
    if incident is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Incident not found",
        )
    return IncidentRead.model_validate(incident)
