"""Hybrid integration configuration API with masked secret responses."""

from __future__ import annotations

import logging
from typing import Annotated, Any, Literal, cast
from urllib.parse import urlsplit
from uuid import UUID

import httpx
from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings
from app.core.config_resolver import (
    ConfigResolutionError,
    ResolvedProjectConfig,
    resolve_integration_record,
    resolve_project_config,
)
from app.core.security import encrypt_secret, is_masked, mask_secret
from app.db import get_db_session
from app.models import ProjectIntegration
from app.schemas import (
    IntegrationCreate,
    IntegrationRead,
    IntegrationTestRequest,
    IntegrationTestResponse,
    IntegrationUpdate,
)
from app.tools.github_pr import GitHubError, parse_repo_slug

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/integrations", tags=["integrations"])

_SECRET_COLUMNS = {
    "github_token": "encrypted_github_token",
    "observability_token": "encrypted_observability_token",
    "webhook_secret": "encrypted_webhook_secret",
    "llm_api_key": "encrypted_llm_api_key",
}


def _masked(value: str | None) -> str | None:
    return mask_secret(value) if value else None


def _encrypt_new(value: str | None) -> str | None:
    if not value or is_masked(value):
        return None
    return encrypt_secret(value)


def _encrypt_update(value: str | None, current: str | None) -> str | None:
    """Retain the stored ciphertext when the client sends a mask or empty value."""
    if value is None or value == "" or is_masked(value):
        return current
    return encrypt_secret(value)


def _provider(value: str) -> Literal["sentry", "otel"]:
    return cast(Literal["sentry", "otel"], value if value in {"sentry", "otel"} else "sentry")


def _to_read(record: ProjectIntegration, settings: Settings) -> IntegrationRead:
    resolved = resolve_integration_record(record, settings)
    return IntegrationRead(
        id=record.id,
        name=record.name,
        repo_url=record.repo_url,
        default_branch=resolved.default_branch,
        is_active=record.is_active,
        github_token=_masked(resolved.github_token),
        observability_provider=_provider(resolved.observability_provider),
        observability_api_url=resolved.observability_api_url,
        observability_token=_masked(resolved.observability_token),
        webhook_secret=_masked(resolved.webhook_secret),
        llm_provider=resolved.llm_provider,
        llm_model=resolved.llm_model,
        llm_api_key=_masked(resolved.llm_api_key),
        sources=resolved.sources,
    )


def _to_read_or_500(record: ProjectIntegration, settings: Settings) -> IntegrationRead:
    try:
        return _to_read(record, settings)
    except ConfigResolutionError as exc:
        logger.error("Integration secret decryption failed: %s", exc)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Integration secrets could not be decrypted",
        ) from exc


@router.get("", response_model=list[IntegrationRead])
async def list_integrations(
    request: Request,
    session: Annotated[AsyncSession, Depends(get_db_session)],
) -> list[IntegrationRead]:
    settings: Settings = request.app.state.settings
    result = await session.execute(
        select(ProjectIntegration)
        .where(ProjectIntegration.is_active.is_(True))
        .order_by(ProjectIntegration.created_at.asc(), ProjectIntegration.id.asc())
    )
    return [
        _to_read_or_500(record, settings) for record in result.scalars().all()
    ]


@router.post("", response_model=IntegrationRead, status_code=status.HTTP_201_CREATED)
async def create_integration(
    payload: IntegrationCreate,
    request: Request,
    session: Annotated[AsyncSession, Depends(get_db_session)],
) -> IntegrationRead:
    settings: Settings = request.app.state.settings
    record = ProjectIntegration(
        name=payload.name,
        repo_url=payload.repo_url,
        default_branch=payload.default_branch,
        is_active=payload.is_active,
        encrypted_github_token=_encrypt_new(payload.github_token),
        observability_provider=payload.observability_provider,
        observability_api_url=payload.observability_api_url or None,
        encrypted_observability_token=_encrypt_new(payload.observability_token),
        encrypted_webhook_secret=_encrypt_new(payload.webhook_secret),
        llm_provider=payload.llm_provider or None,
        llm_model=payload.llm_model or None,
        encrypted_llm_api_key=_encrypt_new(payload.llm_api_key),
    )
    session.add(record)
    try:
        await session.commit()
    except IntegrityError as exc:
        await session.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="An integration for this repository already exists",
        ) from exc
    await session.refresh(record)
    return _to_read_or_500(record, settings)


@router.put("/{integration_id}", response_model=IntegrationRead)
async def update_integration(
    integration_id: UUID,
    payload: IntegrationUpdate,
    request: Request,
    session: Annotated[AsyncSession, Depends(get_db_session)],
) -> IntegrationRead:
    settings: Settings = request.app.state.settings
    record = await session.get(ProjectIntegration, integration_id)
    if record is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Integration not found",
        )

    data: dict[str, Any] = payload.model_dump(exclude_unset=True)
    for field in (
        "name",
        "repo_url",
        "default_branch",
        "is_active",
        "observability_provider",
        "observability_api_url",
        "llm_provider",
        "llm_model",
    ):
        if field in data and data[field] is not None:
            value = data[field]
            if field in {"observability_api_url", "llm_provider", "llm_model"}:
                value = value or None
            setattr(record, field, value)

    for field, column in _SECRET_COLUMNS.items():
        if field in data:
            setattr(
                record,
                column,
                _encrypt_update(data[field], getattr(record, column)),
            )

    try:
        await session.commit()
    except IntegrityError as exc:
        await session.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="An integration for this repository already exists",
        ) from exc
    await session.refresh(record)
    return _to_read_or_500(record, settings)


@router.post("/test", response_model=IntegrationTestResponse)
async def test_integration(
    payload: IntegrationTestRequest,
    request: Request,
    session: Annotated[AsyncSession, Depends(get_db_session)],
) -> IntegrationTestResponse:
    settings: Settings = request.app.state.settings
    if payload.integration_id is not None:
        record = await session.get(ProjectIntegration, payload.integration_id)
        if record is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Integration not found",
            )
        try:
            config = resolve_integration_record(record, settings)
        except ConfigResolutionError as exc:
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail="Integration secrets could not be decrypted",
            ) from exc
    else:
        try:
            config = await resolve_project_config(
                session, payload.repo_url, settings
            )
        except ConfigResolutionError as exc:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail=str(exc),
            ) from exc

    github_token = _override_secret(payload.github_token, config.github_token)
    observability_url = (
        payload.observability_api_url or config.observability_api_url
    )
    observability_token = _override_secret(
        payload.observability_token, config.observability_token
    )

    async with _make_http_client() as client:
        github_ok, github_code, github_message = await _check_github(
            client, settings, config, github_token
        )
        observability_ok, observability_code, observability_message = (
            await _check_observability(client, observability_url, observability_token)
        )

    return IntegrationTestResponse(
        repo_url=config.repo_url or None,
        github_ok=github_ok,
        github_status_code=github_code,
        github_message=github_message,
        observability_ok=observability_ok,
        observability_status_code=observability_code,
        observability_message=observability_message,
        sources=config.sources,
    )


def _override_secret(value: str | None, fallback: str | None) -> str | None:
    if value and not is_masked(value):
        return value
    return fallback


def _make_http_client() -> httpx.AsyncClient:
    return httpx.AsyncClient(
        timeout=httpx.Timeout(15.0),
        follow_redirects=False,
    )


async def _check_github(
    client: httpx.AsyncClient,
    settings: Settings,
    config: ResolvedProjectConfig,
    token: str | None,
) -> tuple[bool, int | None, str]:
    if not config.repo_url:
        return False, None, "No repository configured"
    try:
        owner, repo = parse_repo_slug(config.repo_url)
    except GitHubError as exc:
        return False, None, str(exc)

    headers = {
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "VeriFix-Copilot",
    }
    if token:
        headers["Authorization"] = f"Bearer {token}"

    url = f"{settings.github_api_url.rstrip('/')}/repos/{owner}/{repo}"
    try:
        response = await client.get(url, headers=headers)
    except httpx.HTTPError as exc:
        return False, None, f"GitHub request failed: {exc}"

    if response.status_code == 200:
        return True, response.status_code, "GitHub repository access verified"
    if response.status_code in {401, 403}:
        return (
            False,
            response.status_code,
            "GitHub token is invalid or lacks repository access",
        )
    if response.status_code == 404:
        return (
            False,
            response.status_code,
            "Repository not found or token lacks access",
        )
    return (
        False,
        response.status_code,
        f"GitHub returned HTTP {response.status_code}",
    )


async def _check_observability(
    client: httpx.AsyncClient,
    url: str | None,
    token: str | None,
) -> tuple[bool | None, int | None, str]:
    if not url:
        return None, None, "No observability endpoint configured"

    parsed = urlsplit(url)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        return False, None, "Observability URL must be an absolute http(s) URL"

    headers = {"User-Agent": "VeriFix-Copilot"}
    if token:
        headers["Authorization"] = f"Bearer {token}"

    try:
        response = await client.get(url, headers=headers)
    except httpx.HTTPError as exc:
        return False, None, f"Observability request failed: {exc}"

    if response.status_code < 400:
        return True, response.status_code, "Observability endpoint reachable"
    if response.status_code in {401, 403}:
        return (
            False,
            response.status_code,
            "Observability credentials were rejected",
        )
    return (
        False,
        response.status_code,
        f"Observability returned HTTP {response.status_code}",
    )
