from __future__ import annotations

from typing import Annotated

from fastapi import (
    APIRouter,
    BackgroundTasks,
    Depends,
    HTTPException,
    Query,
    Request,
    status,
)
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import get_db_session
from app.models import Incident, RemediationEvent, RemediationRun
from app.schemas import (
    IncidentListResponse,
    IncidentRead,
    IncidentTraceResponse,
    RemediationEventRead,
    RemediationRunListResponse,
    RemediationRunRead,
    RemediationStartResponse,
)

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
    incident = await _incident_or_404(session, incident_id)
    return IncidentRead.model_validate(incident)


@router.get("/{incident_id}/runs", response_model=RemediationRunListResponse)
async def list_remediation_runs(
    incident_id: str,
    session: Annotated[AsyncSession, Depends(get_db_session)],
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
) -> RemediationRunListResponse:
    await _incident_or_404(session, incident_id)
    total = await session.scalar(
        select(func.count())
        .select_from(RemediationRun)
        .where(RemediationRun.incident_id == incident_id)
    )
    result = await session.execute(
        select(RemediationRun)
        .where(RemediationRun.incident_id == incident_id)
        .order_by(RemediationRun.created_at.desc())
        .limit(limit)
    )
    return RemediationRunListResponse(
        items=[RemediationRunRead.model_validate(run) for run in result.scalars()],
        total=int(total or 0),
    )


@router.get("/{incident_id}/trace", response_model=IncidentTraceResponse)
async def get_incident_trace(
    incident_id: str,
    session: Annotated[AsyncSession, Depends(get_db_session)],
    run_id: Annotated[str | None, Query(max_length=32)] = None,
    limit: Annotated[int, Query(ge=1, le=1000)] = 500,
) -> IncidentTraceResponse:
    await _incident_or_404(session, incident_id)
    selected_run_id = run_id
    if selected_run_id is None:
        selected_run_id = await session.scalar(
            select(RemediationRun.run_id)
            .where(RemediationRun.incident_id == incident_id)
            .order_by(RemediationRun.created_at.desc())
            .limit(1)
        )
    if selected_run_id is None:
        return IncidentTraceResponse(
            incident_id=incident_id,
            run_id=None,
            events=[],
        )
    result = await session.execute(
        select(RemediationEvent)
        .where(
            RemediationEvent.incident_id == incident_id,
            RemediationEvent.run_id == selected_run_id,
        )
        .order_by(RemediationEvent.timestamp.asc())
        .limit(limit)
    )
    return IncidentTraceResponse(
        incident_id=incident_id,
        run_id=selected_run_id,
        events=[RemediationEventRead.model_validate(event) for event in result.scalars()],
    )


@router.post(
    "/{incident_id}/remediate",
    response_model=RemediationStartResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
async def start_remediation(
    incident_id: str,
    request: Request,
    background_tasks: BackgroundTasks,
    session: Annotated[AsyncSession, Depends(get_db_session)],
) -> RemediationStartResponse:
    await _incident_or_404(session, incident_id)
    return await _queue_remediation(incident_id, request, background_tasks)


@router.post(
    "/{incident_id}/retry",
    response_model=RemediationStartResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
async def retry_remediation(
    incident_id: str,
    request: Request,
    background_tasks: BackgroundTasks,
    session: Annotated[AsyncSession, Depends(get_db_session)],
) -> RemediationStartResponse:
    await _incident_or_404(session, incident_id)
    return await _queue_remediation(incident_id, request, background_tasks)


async def _queue_remediation(
    incident_id: str,
    request: Request,
    background_tasks: BackgroundTasks,
) -> RemediationStartResponse:
    service = getattr(request.app.state, "remediation_service", None)
    if service is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Remediation engine is not initialized",
        )
    run_id = await service.enqueue(incident_id)
    if run_id is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Incident not found",
        )
    background_tasks.add_task(service.run, incident_id, run_id)
    return RemediationStartResponse(
        incident_id=incident_id,
        run_id=run_id,
        status="queued",
        message="Remediation queued; follow the incident trace stream.",
    )


async def _incident_or_404(session: AsyncSession, incident_id: str) -> Incident:
    incident = await session.get(Incident, incident_id)
    if incident is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Incident not found",
        )
    return incident
