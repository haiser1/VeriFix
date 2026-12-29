"""CRUD, presets, and background builds for configurable sandbox profiles."""

from __future__ import annotations

import logging
from typing import Annotated
from uuid import UUID

from fastapi import (
    APIRouter,
    BackgroundTasks,
    Depends,
    HTTPException,
    Request,
    status,
)
from pydantic import ValidationError
from sqlalchemy import or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql.elements import ColumnElement

from app.core.auth import get_current_tenant, require_real_workspace
from app.core.logging_config import bind_log_context, safe_error
from app.core.tenancy import TenantContext
from app.db import SessionFactory, get_db_session
from app.models import SandboxProfile, utcnow
from app.sandbox.builder import SandboxImageBuilder
from app.sandbox.dockerfile_gen import compute_config_hash, render_dockerfile
from app.sandbox.repo_analyzer import compute_manifest_hash as compute_profile_manifest_hash
from app.schemas.sandbox import (
    SandboxPresetResponse,
    SandboxProfileCreate,
    SandboxProfileResponse,
    SandboxProfileUpdate,
)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/sandboxes", tags=["sandboxes"])

TenantDep = Annotated[TenantContext, Depends(get_current_tenant)]
RealTenantDep = Annotated[TenantContext, Depends(require_real_workspace)]

_BUILD_FIELDS = frozenset({"ecosystem", "base_image", "system_packages", "language_packages"})

SANDBOX_PRESETS: tuple[SandboxPresetResponse, ...] = (
    SandboxPresetResponse(
        key="python-312-pytest-httpx",
        name="Python 3.12 Pytest + HTTPX",
        ecosystem="python",
        base_image="python:3.12-slim",
        system_packages=[],
        language_packages=["pytest", "httpx", "pytest-asyncio"],
        default_test_command="python -m pytest -q",
    ),
    SandboxPresetResponse(
        key="node-20-ts-vitest-tsx",
        name="Node.js 20 TypeScript Vitest + TSX",
        ecosystem="node",
        base_image="node:20-alpine",
        system_packages=[],
        language_packages=["typescript", "tsx", "vitest", "@types/node"],
        default_test_command="npx vitest run",
    ),
    SandboxPresetResponse(
        key="node-20-js-jest",
        name="Node.js 20 JavaScript Jest",
        ecosystem="node",
        base_image="node:20-alpine",
        system_packages=[],
        language_packages=["jest"],
        default_test_command="npx jest --runInBand",
    ),
    SandboxPresetResponse(
        key="go-122-standard-test",
        name="Golang 1.22 Standard Go Test",
        ecosystem="go",
        base_image="golang:1.22-alpine",
        system_packages=[],
        language_packages=[],
        default_test_command="go test ./...",
    ),
)


def _readable_scope(tenant: TenantContext) -> ColumnElement[bool]:
    return or_(
        SandboxProfile.workspace_id == tenant.workspace_id,
        SandboxProfile.workspace_id.is_(None),
    )


async def _profile_or_404(
    session: AsyncSession,
    profile_id: UUID,
    tenant: TenantContext,
    *,
    mutable: bool = False,
) -> SandboxProfile:
    scope = (
        SandboxProfile.workspace_id == tenant.workspace_id
        if mutable
        else _readable_scope(tenant)
    )
    record = await session.scalar(
        select(SandboxProfile).where(SandboxProfile.id == profile_id, scope)
    )
    if record is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Sandbox profile not found",
        )
    return record


def _profile_payload(record: SandboxProfile) -> dict[str, object]:
    return {
        "name": record.name,
        "generation_mode": record.generation_mode,
        "ecosystem": record.ecosystem,
        "base_image": record.base_image,
        "package_manager": record.package_manager,
        "system_packages": list(record.system_packages or []),
        "language_packages": list(record.language_packages or []),
        "default_test_command": record.default_test_command,
        "memory_limit_mb": record.memory_limit_mb,
        "timeout_seconds": record.timeout_seconds,
    }


async def _build_in_background(
    profile_id: UUID,
    expected_hash: str,
    session_factory: SessionFactory,
    *,
    force: bool = False,
) -> None:
    with bind_log_context(component="sandbox_build"):
        async with session_factory() as session:
            record = await session.get(SandboxProfile, profile_id)
            if record is None or record.manifest_hash != expected_hash:
                logger.info(
                    "sandbox.build_skipped",
                    extra={
                        "event": "sandbox.build_skipped",
                        "profile_id": str(profile_id),
                        "reason": "profile_missing_or_stale_hash",
                    },
                )
                return
            ecosystem = record.ecosystem
            repo_detected = record.is_repo_detected
            dockerfile = (
                None
                if repo_detected
                else render_dockerfile(
                    ecosystem,
                    record.base_image,
                    list(record.system_packages or []),
                    list(record.language_packages or []),
                )
            )

        logger.info(
            "sandbox.build_started",
            extra={
                "event": "sandbox.build_started",
                "profile_id": str(profile_id),
                "ecosystem": ecosystem,
                "manifest_hash": expected_hash,
                "force": force,
            },
        )
        builder: SandboxImageBuilder | None = None
        try:
            builder = SandboxImageBuilder()
            if repo_detected:
                async with session_factory() as build_session:
                    profile = await build_session.get(SandboxProfile, profile_id)
                    if profile is None or profile.manifest_hash != expected_hash:
                        return
                    image_tag = await builder.build_from_profile(build_session, profile)
            else:
                assert dockerfile is not None
                image_tag = await builder.build(
                    ecosystem, expected_hash, dockerfile, force=force
                )
        except Exception as exc:  # noqa: BLE001 - background build failures are persisted
            logger.exception(
                "sandbox.build_failed",
                extra={
                    "event": "sandbox.build_failed",
                    "profile_id": str(profile_id),
                    "ecosystem": ecosystem,
                    "error": safe_error(exc),
                },
            )
            async with session_factory() as session:
                record = await session.get(SandboxProfile, profile_id)
                if record is None or record.manifest_hash != expected_hash:
                    return
                record.build_status = "failed"
                record.build_error = str(exc)[:4000]
                record.last_built_at = utcnow()
                await session.commit()
            return
        finally:
            if builder is not None:
                builder.close()

        async with session_factory() as session:
            record = await session.get(SandboxProfile, profile_id)
            if record is None:
                return
            if repo_detected:
                if record.cached_image_tag == image_tag:
                    record.build_status = "ready"
                    record.build_error = None
                    record.last_built_at = utcnow()
                    status_value = "ready"
                else:
                    status_value = record.build_status
            elif record.manifest_hash != expected_hash:
                record.build_status = "pending"
                record.cached_image_tag = None
                status_value = "pending"
            else:
                record.build_status = "ready"
                record.build_error = None
                record.cached_image_tag = image_tag
                record.last_built_at = utcnow()
                status_value = "ready"
            await session.commit()

        logger.info(
            "sandbox.build_finished",
            extra={
                "event": "sandbox.build_finished",
                "profile_id": str(profile_id),
                "ecosystem": ecosystem,
                "status": status_value,
                "image_tag": image_tag,
            },
        )


@router.get("/presets", response_model=list[SandboxPresetResponse])
async def list_sandbox_presets() -> list[SandboxPresetResponse]:
    return list(SANDBOX_PRESETS)


@router.get("", response_model=list[SandboxProfileResponse])
async def list_sandbox_profiles(
    session: Annotated[AsyncSession, Depends(get_db_session)],
    tenant: TenantDep,
) -> list[SandboxProfileResponse]:
    result = await session.execute(
        select(SandboxProfile)
        .where(_readable_scope(tenant))
        .order_by(SandboxProfile.created_at.asc(), SandboxProfile.id.asc())
    )
    return [SandboxProfileResponse.model_validate(record) for record in result.scalars()]


@router.post(
    "",
    response_model=SandboxProfileResponse,
    status_code=status.HTTP_201_CREATED,
)
async def create_sandbox_profile(
    payload: SandboxProfileCreate,
    session: Annotated[AsyncSession, Depends(get_db_session)],
    tenant: RealTenantDep,
) -> SandboxProfileResponse:
    config_hash = compute_config_hash(
        payload.ecosystem,
        payload.base_image,
        payload.system_packages,
        payload.language_packages,
    )
    record = SandboxProfile(
        workspace_id=tenant.workspace_id,
        name=payload.name,
        generation_mode=payload.generation_mode,
        ecosystem=payload.ecosystem,
        base_image=payload.base_image,
        package_manager=payload.package_manager,
        system_packages=payload.system_packages,
        language_packages=payload.language_packages,
        default_test_command=payload.default_test_command,
        memory_limit_mb=payload.memory_limit_mb,
        timeout_seconds=payload.timeout_seconds,
        manifest_hash=config_hash,
        build_status="pending",
    )
    session.add(record)
    await session.commit()
    await session.refresh(record)
    return SandboxProfileResponse.model_validate(record)


@router.get("/{profile_id}", response_model=SandboxProfileResponse)
async def get_sandbox_profile(
    profile_id: UUID,
    session: Annotated[AsyncSession, Depends(get_db_session)],
    tenant: TenantDep,
) -> SandboxProfileResponse:
    record = await _profile_or_404(session, profile_id, tenant)
    return SandboxProfileResponse.model_validate(record)


@router.put("/{profile_id}", response_model=SandboxProfileResponse)
async def update_sandbox_profile(
    profile_id: UUID,
    payload: SandboxProfileUpdate,
    session: Annotated[AsyncSession, Depends(get_db_session)],
    tenant: RealTenantDep,
) -> SandboxProfileResponse:
    record = await _profile_or_404(session, profile_id, tenant, mutable=True)

    merged = _profile_payload(record)
    for field in payload.model_fields_set:
        merged[field] = getattr(payload, field)
    try:
        validated = SandboxProfileCreate.model_validate(merged)
    except ValidationError as exc:
        raise HTTPException(
            status_code=422,
            detail=str(exc),
        ) from exc

    for field, value in validated.model_dump().items():
        setattr(record, field, value)

    if _BUILD_FIELDS & payload.model_fields_set:
        new_hash = compute_profile_manifest_hash(
            validated.ecosystem,
            validated.base_image,
            validated.package_manager,
            validated.system_packages,
            dict(record.manifest_files or {}),
        )
        if new_hash != record.manifest_hash:
            record.manifest_hash = new_hash
            record.build_status = "pending"
            record.build_error = None
            record.cached_image_tag = None

    await session.commit()
    await session.refresh(record)
    return SandboxProfileResponse.model_validate(record)


@router.delete("/{profile_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_sandbox_profile(
    profile_id: UUID,
    session: Annotated[AsyncSession, Depends(get_db_session)],
    tenant: RealTenantDep,
) -> None:
    record = await _profile_or_404(session, profile_id, tenant, mutable=True)
    await session.delete(record)
    await session.commit()


async def reconcile_interrupted_sandbox_builds(
    session_factory: SessionFactory,
) -> int:
    """Mark builds orphaned by a backend restart as failed so they can be retried."""
    async with session_factory() as session:
        result = await session.execute(
            update(SandboxProfile)
            .where(SandboxProfile.build_status == "building")
            .values(
                build_status="failed",
                build_error=(
                    "Sandbox image build was interrupted by a backend restart; retry the build"
                ),
                last_built_at=utcnow(),
            )
        )
        await session.commit()
        return int(getattr(result, "rowcount", 0) or 0)


@router.post(
    "/{profile_id}/build",
    response_model=SandboxProfileResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
async def build_sandbox_profile(
    profile_id: UUID,
    background_tasks: BackgroundTasks,
    request: Request,
    session: Annotated[AsyncSession, Depends(get_db_session)],
    tenant: RealTenantDep,
    force: bool = False,
) -> SandboxProfileResponse:
    record = await _profile_or_404(session, profile_id, tenant, mutable=True)

    record.build_status = "building"
    record.build_error = None
    await session.commit()
    await session.refresh(record)

    background_tasks.add_task(
        _build_in_background,
        record.id,
        record.manifest_hash,
        request.app.state.session_factory,
        force=force,
    )
    return SandboxProfileResponse.model_validate(record)
