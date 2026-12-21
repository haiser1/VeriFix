"""CRUD API & connection testers for normalized integration spokes."""

from __future__ import annotations

import logging
from typing import Annotated, Any, Literal, Protocol
from uuid import UUID

import httpx
from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.auth import get_current_tenant, require_real_workspace
from app.core.repo import RepoUrlError, normalize_repo_slug
from app.core.security import (
    SecretDecryptionError,
    decrypt_secret,
    encrypt_secret,
    is_masked_or_empty,
    make_secret_hint,
)
from app.core.tenancy import TenantContext, scope_to_workspace
from app.db import get_db_session
from app.integrations.github_app import GitHubAppError, GitHubAppService
from app.integrations.sentry_app import SentryAppError, get_valid_sentry_token
from app.models import (
    LlmIntegration,
    NotificationIntegration,
    ObservabilityIntegration,
    VcsIntegration,
    utcnow,
)
from app.schemas import (
    IntegrationTestResponse,
    LlmIntegrationCreate,
    LlmIntegrationRead,
    LlmIntegrationUpdate,
    NotificationIntegrationCreate,
    NotificationIntegrationRead,
    NotificationIntegrationUpdate,
    ObservabilityIntegrationCreate,
    ObservabilityIntegrationRead,
    ObservabilityIntegrationUpdate,
    VcsIntegrationCreate,
    VcsIntegrationRead,
    VcsIntegrationUpdate,
)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/integrations", tags=["integrations"])

TenantDep = Annotated[TenantContext, Depends(get_current_tenant)]
RealTenantDep = Annotated[TenantContext, Depends(require_real_workspace)]

IntegrationCategory = Literal["vcs", "observability", "llm", "notifications"]


def require_notification_integrations(request: Request) -> None:
    """Hide outbound notification endpoints while the feature flag is off."""
    settings = request.app.state.settings
    if not settings.enable_notification_integrations:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Feature not enabled",
        )


def _encrypt_pair(raw: str | None) -> tuple[str | None, str | None]:
    if not raw:
        return None, None
    return encrypt_secret(raw), make_secret_hint(raw) or None


def _update_secret_pair(
    new_value: str | None,
    current_encrypted: str | None,
    current_hint: str | None,
) -> tuple[str | None, str | None]:
    """Retain stored ciphertext and hint when update value is masked or empty."""
    if is_masked_or_empty(new_value):
        return current_encrypted, current_hint
    assert new_value is not None
    return encrypt_secret(new_value), make_secret_hint(new_value) or None


def _decrypt_for_test(ciphertext: str | None) -> str:
    if not ciphertext:
        return ""
    try:
        return decrypt_secret(ciphertext)
    except SecretDecryptionError as exc:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Stored integration secret could not be decrypted",
        ) from exc


def _obs_read(record: ObservabilityIntegration) -> ObservabilityIntegrationRead:
    return ObservabilityIntegrationRead(
        id=record.id,
        workspace_id=record.workspace_id,
        name=record.name,
        provider=record.provider,
        api_url=record.api_url,
        logs_url=record.logs_url,
        org_slug=record.org_slug,
        auth_mode=record.auth_mode,
        installation_uuid=record.installation_uuid,
        token_expires_at=record.token_expires_at,
        token_hint=record.token_hint,
        has_webhook_secret=bool(record.encrypted_webhook_secret),
        last_tested_at=record.last_tested_at,
        last_test_status=record.last_test_status,
        created_at=record.created_at,
        updated_at=record.updated_at,
    )


class _TenantOwned(Protocol):
    id: Any
    workspace_id: Any


def _visible_to_tenant(record: _TenantOwned, tenant: TenantContext) -> bool:
    if record.workspace_id is None:
        return tenant.single_tenant
    return bool(record.workspace_id == tenant.workspace_id)


async def _get_or_404[T: _TenantOwned](
    session: AsyncSession,
    model: type[T],
    item_id: UUID,
    label: str,
    tenant: TenantContext,
) -> T:
    record = await session.get(model, item_id)
    if record is None or not _visible_to_tenant(record, tenant):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"{label} not found",
        )
    return record


# ---------------------------------------------------------------------------
# VCS Integrations (/api/v1/integrations/vcs)
# ---------------------------------------------------------------------------


@router.get("/vcs", response_model=list[VcsIntegrationRead])
async def list_vcs_integrations(
    session: Annotated[AsyncSession, Depends(get_db_session)],
    tenant: TenantDep,
) -> list[VcsIntegrationRead]:
    result = await session.execute(
        select(VcsIntegration)
        .where(scope_to_workspace(VcsIntegration.workspace_id, tenant))
        .order_by(VcsIntegration.created_at.asc())
    )
    return [VcsIntegrationRead.model_validate(item) for item in result.scalars()]


@router.post(
    "/vcs",
    response_model=VcsIntegrationRead,
    status_code=status.HTTP_201_CREATED,
)
async def create_vcs_integration(
    payload: VcsIntegrationCreate,
    session: Annotated[AsyncSession, Depends(get_db_session)],
    tenant: RealTenantDep,
) -> VcsIntegrationRead:
    encrypted_token, token_hint = _encrypt_pair(payload.token)
    record = VcsIntegration(
        workspace_id=tenant.workspace_id,
        name=payload.name,
        provider=payload.provider,
        api_url=payload.api_url,
        auth_mode="manual_pat",
        encrypted_token=encrypted_token,
        token_hint=token_hint,
    )
    session.add(record)
    await session.commit()
    await session.refresh(record)
    return VcsIntegrationRead.model_validate(record)


@router.get("/vcs/{integration_id}", response_model=VcsIntegrationRead)
async def get_vcs_integration(
    integration_id: UUID,
    session: Annotated[AsyncSession, Depends(get_db_session)],
    tenant: TenantDep,
) -> VcsIntegrationRead:
    record = await _get_or_404(session, VcsIntegration, integration_id, "VCS integration", tenant)
    return VcsIntegrationRead.model_validate(record)


@router.put("/vcs/{integration_id}", response_model=VcsIntegrationRead)
@router.patch("/vcs/{integration_id}", response_model=VcsIntegrationRead)
async def update_vcs_integration(
    integration_id: UUID,
    payload: VcsIntegrationUpdate,
    session: Annotated[AsyncSession, Depends(get_db_session)],
    tenant: RealTenantDep,
) -> VcsIntegrationRead:
    record = await _get_or_404(session, VcsIntegration, integration_id, "VCS integration", tenant)
    if payload.name is not None:
        record.name = payload.name
    if payload.provider is not None:
        record.provider = payload.provider
    if payload.api_url is not None:
        record.api_url = payload.api_url
    if "token" in payload.model_fields_set:
        if not is_masked_or_empty(payload.token):
            record.auth_mode = "manual_pat"
        record.encrypted_token, record.token_hint = _update_secret_pair(
            payload.token, record.encrypted_token, record.token_hint
        )
    await session.commit()
    await session.refresh(record)
    return VcsIntegrationRead.model_validate(record)


@router.delete("/vcs/{integration_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_vcs_integration(
    integration_id: UUID,
    session: Annotated[AsyncSession, Depends(get_db_session)],
    tenant: RealTenantDep,
) -> None:
    record = await _get_or_404(session, VcsIntegration, integration_id, "VCS integration", tenant)
    await session.delete(record)
    await session.commit()


# ---------------------------------------------------------------------------
# Observability Integrations (/api/v1/integrations/observability)
# ---------------------------------------------------------------------------


@router.get("/observability", response_model=list[ObservabilityIntegrationRead])
async def list_observability_integrations(
    session: Annotated[AsyncSession, Depends(get_db_session)],
    tenant: TenantDep,
) -> list[ObservabilityIntegrationRead]:
    result = await session.execute(
        select(ObservabilityIntegration)
        .where(scope_to_workspace(ObservabilityIntegration.workspace_id, tenant))
        .order_by(ObservabilityIntegration.created_at.asc())
    )
    return [_obs_read(item) for item in result.scalars()]


@router.post(
    "/observability",
    response_model=ObservabilityIntegrationRead,
    status_code=status.HTTP_201_CREATED,
)
async def create_observability_integration(
    payload: ObservabilityIntegrationCreate,
    session: Annotated[AsyncSession, Depends(get_db_session)],
    tenant: RealTenantDep,
) -> ObservabilityIntegrationRead:
    encrypted_token, token_hint = _encrypt_pair(payload.api_token)
    encrypted_webhook, _ = _encrypt_pair(payload.webhook_secret)
    record = ObservabilityIntegration(
        workspace_id=tenant.workspace_id,
        name=payload.name,
        provider=payload.provider,
        api_url=payload.api_url or None,
        logs_url=payload.logs_url or None,
        org_slug=payload.org_slug or None,
        auth_mode="manual_token",
        encrypted_api_token=encrypted_token,
        token_hint=token_hint,
        encrypted_webhook_secret=encrypted_webhook,
    )
    session.add(record)
    await session.commit()
    await session.refresh(record)
    return _obs_read(record)


@router.get(
    "/observability/{integration_id}",
    response_model=ObservabilityIntegrationRead,
)
async def get_observability_integration(
    integration_id: UUID,
    session: Annotated[AsyncSession, Depends(get_db_session)],
    tenant: TenantDep,
) -> ObservabilityIntegrationRead:
    record = await _get_or_404(
        session,
        ObservabilityIntegration,
        integration_id,
        "Observability integration",
        tenant,
    )
    return _obs_read(record)


@router.put(
    "/observability/{integration_id}",
    response_model=ObservabilityIntegrationRead,
)
@router.patch(
    "/observability/{integration_id}",
    response_model=ObservabilityIntegrationRead,
)
async def update_observability_integration(
    integration_id: UUID,
    payload: ObservabilityIntegrationUpdate,
    session: Annotated[AsyncSession, Depends(get_db_session)],
    tenant: RealTenantDep,
) -> ObservabilityIntegrationRead:
    record = await _get_or_404(
        session,
        ObservabilityIntegration,
        integration_id,
        "Observability integration",
        tenant,
    )
    if payload.name is not None:
        record.name = payload.name
    if payload.provider is not None:
        record.provider = payload.provider
    if "api_url" in payload.model_fields_set:
        record.api_url = payload.api_url or None
    if "logs_url" in payload.model_fields_set:
        record.logs_url = payload.logs_url or None
    if "org_slug" in payload.model_fields_set:
        record.org_slug = payload.org_slug or None
    if "api_token" in payload.model_fields_set:
        if not is_masked_or_empty(payload.api_token):
            record.auth_mode = "manual_token"
        record.encrypted_api_token, record.token_hint = _update_secret_pair(
            payload.api_token, record.encrypted_api_token, record.token_hint
        )
    if "webhook_secret" in payload.model_fields_set:
        record.encrypted_webhook_secret, _ = _update_secret_pair(
            payload.webhook_secret, record.encrypted_webhook_secret, None
        )
    await session.commit()
    await session.refresh(record)
    return _obs_read(record)


@router.delete(
    "/observability/{integration_id}",
    status_code=status.HTTP_204_NO_CONTENT,
)
async def delete_observability_integration(
    integration_id: UUID,
    session: Annotated[AsyncSession, Depends(get_db_session)],
    tenant: RealTenantDep,
) -> None:
    record = await _get_or_404(
        session,
        ObservabilityIntegration,
        integration_id,
        "Observability integration",
        tenant,
    )
    await session.delete(record)
    await session.commit()


# ---------------------------------------------------------------------------
# LLM Integrations (/api/v1/integrations/llm)
# ---------------------------------------------------------------------------


@router.get("/llm", response_model=list[LlmIntegrationRead])
async def list_llm_integrations(
    session: Annotated[AsyncSession, Depends(get_db_session)],
    tenant: TenantDep,
) -> list[LlmIntegrationRead]:
    result = await session.execute(
        select(LlmIntegration)
        .where(scope_to_workspace(LlmIntegration.workspace_id, tenant))
        .order_by(LlmIntegration.created_at.asc())
    )
    return [LlmIntegrationRead.model_validate(item) for item in result.scalars()]


@router.post(
    "/llm",
    response_model=LlmIntegrationRead,
    status_code=status.HTTP_201_CREATED,
)
async def create_llm_integration(
    payload: LlmIntegrationCreate,
    session: Annotated[AsyncSession, Depends(get_db_session)],
    tenant: RealTenantDep,
) -> LlmIntegrationRead:
    encrypted_key, api_key_hint = _encrypt_pair(payload.api_key)
    record = LlmIntegration(
        workspace_id=tenant.workspace_id,
        name=payload.name,
        provider=payload.provider.strip().lower(),
        base_url=payload.base_url or None,
        fast_model=payload.fast_model,
        reasoning_model=payload.reasoning_model,
        encrypted_api_key=encrypted_key,
        api_key_hint=api_key_hint,
    )
    session.add(record)
    await session.commit()
    await session.refresh(record)
    return LlmIntegrationRead.model_validate(record)


@router.get("/llm/{integration_id}", response_model=LlmIntegrationRead)
async def get_llm_integration(
    integration_id: UUID,
    session: Annotated[AsyncSession, Depends(get_db_session)],
    tenant: TenantDep,
) -> LlmIntegrationRead:
    record = await _get_or_404(session, LlmIntegration, integration_id, "LLM integration", tenant)
    return LlmIntegrationRead.model_validate(record)


@router.put("/llm/{integration_id}", response_model=LlmIntegrationRead)
@router.patch("/llm/{integration_id}", response_model=LlmIntegrationRead)
async def update_llm_integration(
    integration_id: UUID,
    payload: LlmIntegrationUpdate,
    session: Annotated[AsyncSession, Depends(get_db_session)],
    tenant: RealTenantDep,
) -> LlmIntegrationRead:
    record = await _get_or_404(session, LlmIntegration, integration_id, "LLM integration", tenant)
    if payload.name is not None:
        record.name = payload.name
    if payload.provider is not None:
        record.provider = payload.provider.strip().lower()
    if "base_url" in payload.model_fields_set:
        record.base_url = payload.base_url or None
    if payload.fast_model is not None:
        record.fast_model = payload.fast_model
    if payload.reasoning_model is not None:
        record.reasoning_model = payload.reasoning_model
    if "api_key" in payload.model_fields_set:
        record.encrypted_api_key, record.api_key_hint = _update_secret_pair(
            payload.api_key, record.encrypted_api_key, record.api_key_hint
        )
    await session.commit()
    await session.refresh(record)
    return LlmIntegrationRead.model_validate(record)


@router.delete("/llm/{integration_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_llm_integration(
    integration_id: UUID,
    session: Annotated[AsyncSession, Depends(get_db_session)],
    tenant: RealTenantDep,
) -> None:
    record = await _get_or_404(session, LlmIntegration, integration_id, "LLM integration", tenant)
    await session.delete(record)
    await session.commit()


# ---------------------------------------------------------------------------
# Notification Integrations (/api/v1/integrations/notifications)
# ---------------------------------------------------------------------------


@router.get(
    "/notifications",
    response_model=list[NotificationIntegrationRead],
    dependencies=[Depends(require_notification_integrations)],
)
async def list_notification_integrations(
    session: Annotated[AsyncSession, Depends(get_db_session)],
    tenant: TenantDep,
) -> list[NotificationIntegrationRead]:
    result = await session.execute(
        select(NotificationIntegration)
        .where(scope_to_workspace(NotificationIntegration.workspace_id, tenant))
        .order_by(NotificationIntegration.created_at.asc())
    )
    return [NotificationIntegrationRead.model_validate(item) for item in result.scalars()]


@router.post(
    "/notifications",
    response_model=NotificationIntegrationRead,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(require_notification_integrations)],
)
async def create_notification_integration(
    payload: NotificationIntegrationCreate,
    session: Annotated[AsyncSession, Depends(get_db_session)],
    tenant: RealTenantDep,
) -> NotificationIntegrationRead:
    encrypted_url, webhook_hint = _encrypt_pair(payload.webhook_url)
    record = NotificationIntegration(
        workspace_id=tenant.workspace_id,
        name=payload.name,
        provider=payload.provider,
        encrypted_webhook_url=encrypted_url or "",
        webhook_hint=webhook_hint,
    )
    session.add(record)
    await session.commit()
    await session.refresh(record)
    return NotificationIntegrationRead.model_validate(record)


@router.get(
    "/notifications/{integration_id}",
    response_model=NotificationIntegrationRead,
    dependencies=[Depends(require_notification_integrations)],
)
async def get_notification_integration(
    integration_id: UUID,
    session: Annotated[AsyncSession, Depends(get_db_session)],
    tenant: TenantDep,
) -> NotificationIntegrationRead:
    record = await _get_or_404(
        session,
        NotificationIntegration,
        integration_id,
        "Notification integration",
        tenant,
    )
    return NotificationIntegrationRead.model_validate(record)


@router.put(
    "/notifications/{integration_id}",
    response_model=NotificationIntegrationRead,
    dependencies=[Depends(require_notification_integrations)],
)
@router.patch(
    "/notifications/{integration_id}",
    response_model=NotificationIntegrationRead,
    dependencies=[Depends(require_notification_integrations)],
)
async def update_notification_integration(
    integration_id: UUID,
    payload: NotificationIntegrationUpdate,
    session: Annotated[AsyncSession, Depends(get_db_session)],
    tenant: RealTenantDep,
) -> NotificationIntegrationRead:
    record = await _get_or_404(
        session,
        NotificationIntegration,
        integration_id,
        "Notification integration",
        tenant,
    )
    if payload.name is not None:
        record.name = payload.name
    if payload.provider is not None:
        record.provider = payload.provider
    if "webhook_url" in payload.model_fields_set:
        encrypted_url, webhook_hint = _update_secret_pair(
            payload.webhook_url, record.encrypted_webhook_url, record.webhook_hint
        )
        record.encrypted_webhook_url = encrypted_url or ""
        record.webhook_hint = webhook_hint
    await session.commit()
    await session.refresh(record)
    return NotificationIntegrationRead.model_validate(record)


@router.delete(
    "/notifications/{integration_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    dependencies=[Depends(require_notification_integrations)],
)
async def delete_notification_integration(
    integration_id: UUID,
    session: Annotated[AsyncSession, Depends(get_db_session)],
    tenant: RealTenantDep,
) -> None:
    record = await _get_or_404(
        session,
        NotificationIntegration,
        integration_id,
        "Notification integration",
        tenant,
    )
    await session.delete(record)
    await session.commit()


# ---------------------------------------------------------------------------
# Connection Tester (/api/v1/integrations/{category}/{id}/test)
# ---------------------------------------------------------------------------


_LLM_DEFAULT_BASES = {
    "openai": "https://api.openai.com/v1",
    "openrouter": "https://openrouter.ai/api/v1",
    "groq": "https://api.groq.com/openai/v1",
    "ollama": "http://localhost:11434/v1",
    "gemini": "https://generativelanguage.googleapis.com/v1beta",
    "anthropic": "https://api.anthropic.com/v1",
}


@router.post(
    "/{category}/{integration_id}/test",
    response_model=IntegrationTestResponse,
)
async def test_integration_connection(
    category: IntegrationCategory,
    integration_id: UUID,
    request: Request,
    session: Annotated[AsyncSession, Depends(get_db_session)],
    tenant: RealTenantDep,
    repo_url: Annotated[str | None, Query()] = None,
) -> IntegrationTestResponse:
    if category == "notifications":
        require_notification_integrations(request)
    now = utcnow()
    if category == "vcs":
        record = await _get_or_404(
            session, VcsIntegration, integration_id, "VCS integration", tenant
        )
        if record.auth_mode == "github_app":
            if record.installation_id is None:
                ok, status_code, message = (
                    False,
                    None,
                    "GitHub App installation is missing",
                )
            else:
                service = GitHubAppService(
                    settings=request.app.state.settings,
                    redis_client=getattr(request.app.state, "redis", None),
                )
                try:
                    token = await service.get_installation_token(record.installation_id)
                    if repo_url:
                        ok, status_code, message = await _test_vcs(
                            record.api_url, token, repo_url=repo_url
                        )
                    else:
                        ok, status_code, message = await _probe(
                            "GET",
                            f"{record.api_url.rstrip('/')}/installation/repositories",
                            headers={
                                "Authorization": f"Bearer {token}",
                                "Accept": "application/vnd.github+json",
                                "User-Agent": "VeriFix-Copilot",
                            },
                        )
                except GitHubAppError as exc:
                    ok, status_code, message = False, None, str(exc)
                finally:
                    await service.aclose()
        else:
            token = _decrypt_for_test(record.encrypted_token)
            ok, status_code, message = await _test_vcs(
                record.api_url, token, repo_url=repo_url
            )
        record.last_tested_at = now
        record.last_test_status = "ok" if ok else "error"
        await session.commit()
        return IntegrationTestResponse(
            category=category,
            integration_id=integration_id,
            ok=ok,
            status_code=status_code,
            message=message,
            last_tested_at=record.last_tested_at,
            last_test_status=record.last_test_status,
        )

    if category == "observability":
        obs_record = await _get_or_404(
            session,
            ObservabilityIntegration,
            integration_id,
            "Observability integration",
            tenant,
        )
        try:
            token = (
                await get_valid_sentry_token(session, obs_record)
                if obs_record.auth_mode == "sentry_app"
                else _decrypt_for_test(obs_record.encrypted_api_token)
            )
        except SentryAppError as exc:
            ok, status_code, message = False, None, str(exc)
        else:
            ok, status_code, message = await _test_observability(
                obs_record.api_url, obs_record.logs_url, token
            )
        obs_record.last_tested_at = now
        obs_record.last_test_status = "ok" if ok else "error"
        await session.commit()
        return IntegrationTestResponse(
            category=category,
            integration_id=integration_id,
            ok=ok,
            status_code=status_code,
            message=message,
            last_tested_at=obs_record.last_tested_at,
            last_test_status=obs_record.last_test_status,
        )

    if category == "llm":
        llm_record = await _get_or_404(
            session, LlmIntegration, integration_id, "LLM integration", tenant
        )
        api_key = _decrypt_for_test(llm_record.encrypted_api_key)
        ok, status_code, message = await _test_llm(
            llm_record.provider, llm_record.base_url, api_key
        )
        llm_record.last_tested_at = now
        llm_record.last_test_status = "ok" if ok else "error"
        await session.commit()
        return IntegrationTestResponse(
            category=category,
            integration_id=integration_id,
            ok=ok,
            status_code=status_code,
            message=message,
            last_tested_at=llm_record.last_tested_at,
            last_test_status=llm_record.last_test_status,
        )

    notif_record = await _get_or_404(
        session,
        NotificationIntegration,
        integration_id,
        "Notification integration",
        tenant,
    )
    webhook_url = _decrypt_for_test(notif_record.encrypted_webhook_url)
    ok, status_code, message = await _test_notification(webhook_url)
    notif_record.last_tested_at = now
    notif_record.last_test_status = "ok" if ok else "error"
    await session.commit()
    return IntegrationTestResponse(
        category=category,
        integration_id=integration_id,
        ok=ok,
        status_code=status_code,
        message=message,
        last_tested_at=notif_record.last_tested_at,
        last_test_status=notif_record.last_test_status,
    )


async def _test_vcs(
    api_url: str, token: str, *, repo_url: str | None = None
) -> tuple[bool, int | None, str]:
    if not token:
        return False, None, "VCS token is missing"
    endpoint = "/user"
    if repo_url:
        try:
            slug = normalize_repo_slug(repo_url)
        except RepoUrlError as exc:
            return False, None, str(exc)
        endpoint = f"/repos/{slug}"
    url = f"{api_url.rstrip('/')}{endpoint}"
    headers = {
        "Authorization": f"Bearer {token}",
        "Accept": "application/vnd.github+json",
        "User-Agent": "VeriFix-Copilot",
    }
    return await _probe("GET", url, headers=headers)


async def _test_observability(
    api_url: str | None, logs_url: str | None, token: str
) -> tuple[bool, int | None, str]:
    headers = {"Accept": "application/json", "User-Agent": "VeriFix-Copilot"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    if api_url:
        base = api_url.rstrip("/")
        if not base.endswith("/api/0"):
            base = f"{base}/api/0"
        return await _probe("GET", f"{base}/", headers=headers)
    if logs_url:
        return await _probe("GET", logs_url.rstrip("/"), headers=headers)
    return False, None, "Observability api_url or logs_url is required"


async def _test_llm(
    provider: str, base_url: str | None, api_key: str
) -> tuple[bool, int | None, str]:
    norm_provider = (provider or "").strip().lower()
    if norm_provider != "ollama" and not api_key:
        return False, None, "LLM API key is missing"
    effective_base = (base_url or _LLM_DEFAULT_BASES.get(norm_provider, "")).rstrip("/")
    if not effective_base:
        return False, None, f"Base URL is required for provider '{provider}'"

    url = f"{effective_base}/models"
    headers: dict[str, str] = {"User-Agent": "VeriFix-Copilot"}
    if norm_provider == "gemini":
        headers["x-goog-api-key"] = api_key
    elif norm_provider == "anthropic":
        headers["x-api-key"] = api_key
        headers["anthropic-version"] = "2023-06-01"
    elif api_key:
        headers["Authorization"] = f"Bearer {api_key}"

    return await _probe("GET", url, headers=headers)


async def _test_notification(webhook_url: str) -> tuple[bool, int | None, str]:
    if not webhook_url:
        return False, None, "Notification webhook URL is missing"
    return await _probe(
        "POST",
        webhook_url,
        json_body={"text": "VeriFix integration test: connection OK"},
    )


async def _probe(
    method: str,
    url: str,
    *,
    headers: dict[str, str] | None = None,
    json_body: dict[str, str] | None = None,
) -> tuple[bool, int | None, str]:
    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(10.0)) as client:
            response = await client.request(method, url, headers=headers, json=json_body)
    except httpx.HTTPError as exc:
        return False, None, f"Connection failed: {exc}"

    ok = 200 <= response.status_code < 300
    msg = "Connection successful" if ok else f"HTTP {response.status_code}"
    return ok, response.status_code, msg
