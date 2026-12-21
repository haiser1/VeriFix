from __future__ import annotations

from typing import Annotated, Any, Literal
from uuid import UUID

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

from app.core.auth import get_current_tenant
from app.core.tenancy import TenantContext, scope_to_workspace
from app.db import get_db_session
from app.models import Incident, Project, RemediationEvent, RemediationRun
from app.orchestrator.service import (
    enqueue_remediation_run,
    prepare_resume_run,
    prepare_retry_run,
    run_remediation,
)
from app.schemas import (
    IncidentListResponse,
    IncidentRead,
    IncidentTraceResponse,
    RemediationEventRead,
    RemediationRunListResponse,
    RemediationStartResponse,
    remediation_run_read,
)

router = APIRouter(prefix="/incidents", tags=["incidents"])

TenantDep = Annotated[TenantContext, Depends(get_current_tenant)]


@router.get("", response_model=IncidentListResponse)
async def list_incidents(
    session: Annotated[AsyncSession, Depends(get_db_session)],
    tenant: TenantDep,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
    project_id: Annotated[UUID | None, Query()] = None,
) -> IncidentListResponse:
    scope = scope_to_workspace(Incident.workspace_id, tenant)
    if project_id is not None:
        scope &= await _project_incident_filter(session, tenant, project_id)
    total = await session.scalar(
        select(func.count()).select_from(Incident).where(scope)
    )
    result = await session.execute(
        select(Incident)
        .where(scope)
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
    tenant: TenantDep,
) -> IncidentRead:
    incident = await _incident_or_404(session, incident_id, tenant)
    return IncidentRead.model_validate(incident)


@router.get("/{incident_id}/runs", response_model=RemediationRunListResponse)
async def list_remediation_runs(
    incident_id: str,
    request: Request,
    session: Annotated[AsyncSession, Depends(get_db_session)],
    tenant: TenantDep,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
) -> RemediationRunListResponse:
    await _incident_or_404(session, incident_id, tenant)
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
    showcase = request.app.state.settings.validated_demo_showcase_pr_url
    return RemediationRunListResponse(
        items=[
            remediation_run_read(run, showcase_pr_url=showcase)
            for run in result.scalars()
        ],
        total=int(total or 0),
    )


@router.get("/{incident_id}/trace", response_model=IncidentTraceResponse)
async def get_incident_trace(
    incident_id: str,
    session: Annotated[AsyncSession, Depends(get_db_session)],
    tenant: TenantDep,
    run_id: Annotated[str | None, Query(max_length=32)] = None,
    limit: Annotated[int, Query(ge=1, le=1000)] = 500,
) -> IncidentTraceResponse:
    await _incident_or_404(session, incident_id, tenant)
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
    tenant: TenantDep,
) -> RemediationStartResponse:
    await _incident_or_404(session, incident_id, tenant)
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
    tenant: TenantDep,
    mode: Annotated[Literal["failed", "full"], Query()] = "failed",
) -> RemediationStartResponse:
    await _incident_or_404(session, incident_id, tenant)
    service = _remediation_service(request)
    run_id, outcome = await prepare_retry_run(service, incident_id, mode=mode)
    if outcome in {"not_found", "invalid"}:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="No remediation run found to retry",
        )
    if outcome == "not_retryable":
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="No failed remediation run is available to retry",
        )
    if outcome == "busy" or run_id is None:
        return RemediationStartResponse(
            incident_id=incident_id,
            run_id=run_id,
            status="queued",
            message=(
                "Another remediation run is active for this incident; following the existing run."
            ),
        )
    background_tasks.add_task(
        run_remediation,
        service,
        incident_id,
        run_id,
        resume=mode == "failed",
    )
    return RemediationStartResponse(
        incident_id=incident_id,
        run_id=run_id,
        status="queued",
        message=(
            "Retrying the failed pipeline from its checkpoint."
            if mode == "failed"
            else "Retrying the entire pipeline in a new remediation run."
        ),
    )


@router.post(
    "/{incident_id}/stop",
    response_model=RemediationStartResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
async def stop_remediation(
    incident_id: str,
    request: Request,
    session: Annotated[AsyncSession, Depends(get_db_session)],
    tenant: TenantDep,
    run_id: Annotated[str | None, Query(max_length=32)] = None,
) -> RemediationStartResponse:
    await _incident_or_404(session, incident_id, tenant)
    service = _remediation_service(request)
    request_stop = getattr(service, "request_stop", None)
    if not callable(request_stop):
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Remediation engine does not support stopping",
        )
    target_run_id, outcome = await request_stop(incident_id, run_id)
    if outcome == "not_found":
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Remediation run not found",
        )
    if outcome == "not_active":
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="No active remediation run to stop",
        )
    if outcome == "paused":
        return RemediationStartResponse(
            incident_id=incident_id,
            run_id=target_run_id,
            status="paused",
            message="Remediation is already paused.",
        )
    return RemediationStartResponse(
        incident_id=incident_id,
        run_id=target_run_id,
        status="pausing",
        message="Stop requested; remediation will pause at the next safe checkpoint.",
    )


@router.post(
    "/{incident_id}/resume",
    response_model=RemediationStartResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
async def resume_remediation(
    incident_id: str,
    request: Request,
    background_tasks: BackgroundTasks,
    session: Annotated[AsyncSession, Depends(get_db_session)],
    tenant: TenantDep,
) -> RemediationStartResponse:
    await _incident_or_404(session, incident_id, tenant)
    service = _remediation_service(request)
    run_id, outcome = await prepare_resume_run(service, incident_id)
    if outcome == "not_supported":
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Remediation engine does not support resume",
        )
    if outcome == "not_found":
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="No remediation run found to resume",
        )
    if outcome == "not_paused":
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="No paused remediation run to resume",
        )
    if outcome == "busy" or run_id is None:
        return RemediationStartResponse(
            incident_id=incident_id,
            run_id=run_id,
            status="queued",
            message=(
                "Another remediation run is active for this incident; following the existing run."
            ),
        )
    background_tasks.add_task(
        run_remediation,
        service,
        incident_id,
        run_id,
        resume=True,
    )
    return RemediationStartResponse(
        incident_id=incident_id,
        run_id=run_id,
        status="queued",
        message="Resuming the paused remediation from its saved checkpoint.",
    )


def _remediation_service(request: Request) -> Any:
    service = getattr(request.app.state, "remediation_service", None)
    if service is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Remediation engine is not initialized",
        )
    return service


async def _queue_remediation(
    incident_id: str,
    request: Request,
    background_tasks: BackgroundTasks,
    *,
    resume: bool = False,
) -> RemediationStartResponse:
    service = _remediation_service(request)
    run_id, created = await enqueue_remediation_run(service, incident_id)
    if run_id is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Incident not found",
        )
    if created:
        background_tasks.add_task(
            run_remediation,
            service,
            incident_id,
            run_id,
            resume=resume,
        )
    return RemediationStartResponse(
        incident_id=incident_id,
        run_id=run_id,
        status="queued",
        message=(
            "Remediation queued; follow the incident trace stream."
            if created
            else "Remediation is already active for this incident; following the existing run."
        ),
    )


async def _project_incident_filter(
    session: AsyncSession,
    tenant: TenantContext,
    project_id: UUID,
) -> Any:
    project = await session.scalar(
        select(Project).where(
            Project.id == project_id,
            scope_to_workspace(Project.workspace_id, tenant),
        )
    )
    if project is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Project not found",
        )
    if project.repo_url:
        return Incident.repo_url == project.repo_url
    if project.service_name:
        return Incident.service_name == project.service_name
    return Incident.service_name == project.name


async def _incident_or_404(
    session: AsyncSession,
    incident_id: str,
    tenant: TenantContext,
) -> Incident:
    incident = await session.scalar(
        select(Incident).where(
            Incident.incident_id == incident_id,
            scope_to_workspace(Incident.workspace_id, tenant),
        )
    )
    if incident is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Incident not found",
        )
    return incident
