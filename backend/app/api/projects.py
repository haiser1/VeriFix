"""CRUD API & resolved-status endpoint for Hub Projects."""

from __future__ import annotations

import logging
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Request, status
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.api.sandboxes import _build_in_background
from app.config import Settings
from app.core.auth import get_current_tenant, require_real_workspace
from app.core.config_resolver import (
    ConfigResolutionError,
    resolve_project_config,
    resolve_project_record,
)
from app.core.logging_config import safe_error, safe_repo_slug
from app.core.tenancy import TenantContext, scope_to_workspace
from app.db import get_db_session
from app.models import (
    LlmIntegration,
    NotificationIntegration,
    ObservabilityIntegration,
    Project,
    SandboxProfile,
    VcsIntegration,
)
from app.sandbox.provisioning import ensure_auto_sandbox_profile
from app.schemas import (
    ProjectCreate,
    ProjectRead,
    ProjectResolvedStatusRead,
    ProjectUpdate,
)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/projects", tags=["projects"])

TenantDep = Annotated[TenantContext, Depends(get_current_tenant)]
# Demo workspaces never create or edit repo-backed projects.
RealTenantDep = Annotated[TenantContext, Depends(require_real_workspace)]


async def _verify_fk_targets(
    session: AsyncSession,
    *,
    workspace_id: UUID,
    vcs_id: UUID | None = None,
    obs_id: UUID | None = None,
    llm_id: UUID | None = None,
    notif_id: UUID | None = None,
    sandbox_id: UUID | None = None,
) -> None:
    checks: list[tuple[type[object], UUID | None, str]] = [
        (VcsIntegration, vcs_id, "vcs_integration_id"),
        (ObservabilityIntegration, obs_id, "observability_integration_id"),
        (LlmIntegration, llm_id, "llm_integration_id"),
        (NotificationIntegration, notif_id, "notification_integration_id"),
        (SandboxProfile, sandbox_id, "sandbox_profile_id"),
    ]
    for model, target_id, field_name in checks:
        if target_id is None:
            continue
        record = await session.get(model, target_id)
        if record is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Referenced {field_name} ({target_id}) not found",
            )
        owner = getattr(record, "workspace_id", None)
        if owner is not None and owner != workspace_id:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Referenced {field_name} ({target_id}) not found",
            )


@router.get("", response_model=list[ProjectRead])
async def list_projects(
    session: Annotated[AsyncSession, Depends(get_db_session)],
    tenant: TenantDep,
) -> list[ProjectRead]:
    result = await session.execute(
        select(Project)
        .where(scope_to_workspace(Project.workspace_id, tenant))
        .order_by(Project.created_at.asc(), Project.id.asc())
    )
    return [ProjectRead.model_validate(item) for item in result.scalars()]


@router.post("", response_model=ProjectRead, status_code=status.HTTP_201_CREATED)
async def create_project(
    payload: ProjectCreate,
    request: Request,
    background_tasks: BackgroundTasks,
    session: Annotated[AsyncSession, Depends(get_db_session)],
    tenant: RealTenantDep,
) -> ProjectRead:
    await _verify_fk_targets(
        session,
        workspace_id=tenant.workspace_id,
        vcs_id=payload.vcs_integration_id,
        obs_id=payload.observability_integration_id,
        llm_id=payload.llm_integration_id,
        notif_id=payload.notification_integration_id,
        sandbox_id=payload.sandbox_profile_id,
    )
    record = Project(
        workspace_id=tenant.workspace_id,
        name=payload.name,
        repo_url=payload.repo_url,
        default_branch=payload.default_branch,
        service_name=payload.service_name,
        observability_project_slug=payload.observability_project_slug,
        vcs_integration_id=payload.vcs_integration_id,
        observability_integration_id=payload.observability_integration_id,
        llm_integration_id=payload.llm_integration_id,
        notification_integration_id=payload.notification_integration_id,
        sandbox_profile_id=payload.sandbox_profile_id,
        branch_prefix=payload.branch_prefix,
        confidence_threshold=payload.confidence_threshold,
        test_command_override=payload.test_command_override,
        auto_remediate=payload.auto_remediate,
        is_active=payload.is_active,
    )
    session.add(record)
    try:
        await session.commit()
    except IntegrityError as exc:
        await session.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="A project with this repo_url or service_name already exists",
        ) from exc
    await session.refresh(record)
    if payload.sandbox_profile_id is None:
        await _auto_provision_sandbox(record, request, session, background_tasks)
        await session.refresh(record)
    return ProjectRead.model_validate(record)


async def _auto_provision_sandbox(
    record: Project,
    request: Request,
    session: AsyncSession,
    background_tasks: BackgroundTasks | None = None,
) -> None:
    """Attach a repo-aware sandbox profile detected from the GitHub repository."""
    if not record.repo_url:
        return
    settings: Settings = request.app.state.settings
    try:
        config = await resolve_project_config(
            session,
            repo_url=record.repo_url,
            settings=settings,
            workspace_id=record.workspace_id,
            redis=getattr(request.app.state, "redis", None),
        )
        profile = await ensure_auto_sandbox_profile(session, record, config)
        if background_tasks is not None and profile.is_repo_detected:
            profile.build_status = "building"
            profile.build_error = None
            await session.commit()
            background_tasks.add_task(
                _build_in_background,
                profile.id,
                profile.manifest_hash,
                request.app.state.session_factory,
            )
    except Exception as exc:  # noqa: BLE001 - provisioning must not block the request
        logger.warning(
            "project.sandbox_auto_provision_failed",
            extra={
                "event": "project.sandbox_auto_provision_failed",
                "repo": safe_repo_slug(record.repo_url),
                "error": safe_error(exc),
            },
        )
        await session.rollback()


@router.get("/{project_id}", response_model=ProjectRead)
async def get_project(
    project_id: UUID,
    session: Annotated[AsyncSession, Depends(get_db_session)],
    tenant: TenantDep,
) -> ProjectRead:
    record = await session.scalar(
        select(Project).where(
            Project.id == project_id,
            scope_to_workspace(Project.workspace_id, tenant),
        )
    )
    if record is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Project not found",
        )
    return ProjectRead.model_validate(record)


@router.put("/{project_id}", response_model=ProjectRead)
@router.patch("/{project_id}", response_model=ProjectRead)
async def update_project(
    project_id: UUID,
    payload: ProjectUpdate,
    request: Request,
    background_tasks: BackgroundTasks,
    session: Annotated[AsyncSession, Depends(get_db_session)],
    tenant: RealTenantDep,
) -> ProjectRead:
    record = await session.scalar(
        select(Project).where(
            Project.id == project_id,
            scope_to_workspace(Project.workspace_id, tenant),
        )
    )
    if record is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Project not found",
        )

    await _verify_fk_targets(
        session,
        workspace_id=tenant.workspace_id,
        vcs_id=payload.vcs_integration_id
        if "vcs_integration_id" in payload.model_fields_set
        else None,
        obs_id=payload.observability_integration_id
        if "observability_integration_id" in payload.model_fields_set
        else None,
        llm_id=payload.llm_integration_id
        if "llm_integration_id" in payload.model_fields_set
        else None,
        notif_id=payload.notification_integration_id
        if "notification_integration_id" in payload.model_fields_set
        else None,
        sandbox_id=payload.sandbox_profile_id
        if "sandbox_profile_id" in payload.model_fields_set
        else None,
    )

    current_profile = (
        await session.get(SandboxProfile, record.sandbox_profile_id)
        if record.sandbox_profile_id is not None
        else None
    )
    requested_profile_id = (
        payload.sandbox_profile_id
        if "sandbox_profile_id" in payload.model_fields_set
        else record.sandbox_profile_id
    )

    for field in payload.model_fields_set:
        setattr(record, field, getattr(payload, field))

    if requested_profile_id is not None:
        record.sandbox_profile_id = requested_profile_id
    elif current_profile is not None and current_profile.is_repo_detected:
        # "Auto-detect from repository" keeps the auto-detected profile so it
        # can be refreshed against the repo.
        record.sandbox_profile_id = current_profile.id
    else:
        record.sandbox_profile_id = None

    try:
        await session.commit()
    except IntegrityError as exc:
        await session.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="A project with this repo_url or service_name already exists",
        ) from exc
    await session.refresh(record)

    linked_profile = (
        await session.get(SandboxProfile, record.sandbox_profile_id)
        if record.sandbox_profile_id is not None
        else None
    )
    if linked_profile is None or linked_profile.is_repo_detected:
        # Same mechanism as create: detect the repository, read its manifests,
        # and keep the sandbox profile in step with the repo.
        await _auto_provision_sandbox(record, request, session, background_tasks)
        await session.refresh(record)
    return ProjectRead.model_validate(record)


@router.delete("/{project_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_project(
    project_id: UUID,
    session: Annotated[AsyncSession, Depends(get_db_session)],
    tenant: RealTenantDep,
) -> None:
    record = await session.scalar(
        select(Project).where(
            Project.id == project_id,
            scope_to_workspace(Project.workspace_id, tenant),
        )
    )
    if record is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Project not found",
        )
    await session.delete(record)
    await session.commit()


@router.get("/{project_id}/resolved-status", response_model=ProjectResolvedStatusRead)
async def get_project_resolved_status(
    project_id: UUID,
    request: Request,
    session: Annotated[AsyncSession, Depends(get_db_session)],
    tenant: TenantDep,
) -> ProjectResolvedStatusRead:
    record = await session.scalar(
        select(Project)
        .where(
            Project.id == project_id,
            scope_to_workspace(Project.workspace_id, tenant),
        )
        .options(
            selectinload(Project.vcs_integration),
            selectinload(Project.observability_integration),
            selectinload(Project.llm_integration),
            selectinload(Project.notification_integration),
            selectinload(Project.sandbox_profile),
        )
    )
    if record is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Project not found",
        )
    settings: Settings = request.app.state.settings
    try:
        resolved = await resolve_project_record(
            record,
            settings,
            db=session,
            redis=getattr(request.app.state, "redis", None),
        )
    except ConfigResolutionError as exc:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=str(exc),
        ) from exc

    return ProjectResolvedStatusRead(
        project_id=record.id,
        repo_url=resolved.repo_url,
        service_name=resolved.service_name,
        default_branch=resolved.default_branch,
        branch_prefix=resolved.branch_prefix,
        confidence_threshold=resolved.confidence_threshold,
        sources=resolved.sources,
        vcs_configured=bool(resolved.vcs.token),
        observability_configured=bool(
            resolved.observability.api_url or resolved.observability.logs_url
        ),
        llm_configured=bool(
            resolved.llm.provider and (resolved.llm.api_key or resolved.llm.provider == "ollama")
        ),
        notification_configured=bool(resolved.notification.webhook_url),
        vcs_provider=resolved.vcs.provider,
        observability_provider=resolved.observability.provider,
        llm_provider=resolved.llm.provider,
        llm_fast_model=resolved.llm.fast_model,
        llm_reasoning_model=resolved.llm.reasoning_model,
        notification_provider=resolved.notification.provider,
    )
