"""Hybrid integration configuration: 5-table PostgreSQL first, .env fallback."""

from __future__ import annotations

from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, SecretStr, model_validator
from sqlalchemy import inspect as sa_inspect
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.config import Settings, get_settings
from app.core.repo import RepoUrlError, normalize_repo_slug
from app.core.security import SecretDecryptionError, decrypt_secret
from app.integrations.github_app import GitHubAppError, GitHubAppService
from app.integrations.sentry_app import SentryAppError, get_valid_sentry_token
from app.models import (
    LlmIntegration,
    NotificationIntegration,
    ObservabilityIntegration,
    Project,
    SandboxProfile,
    VcsIntegration,
    Workspace,
)

ConfigSource = Literal["database", "env", "none"]


class ConfigResolutionError(RuntimeError):
    """Raised when project configuration cannot be resolved safely."""


class ResolvedVcsConfig(BaseModel):
    model_config = ConfigDict(frozen=True)

    provider: str = "github"
    api_url: str = "https://api.github.com"
    token: str | None = None
    auth_mode: str = "manual_pat"
    installation_id: int | None = None


class ResolvedObservabilityConfig(BaseModel):
    model_config = ConfigDict(frozen=True)

    provider: str = "sentry"
    api_url: str | None = None
    logs_url: str | None = None
    org_slug: str | None = None
    project_slug: str | None = None
    api_token: str | None = None
    webhook_secret: str | None = None
    auth_mode: str = "manual_token"
    installation_uuid: str | None = None


class ResolvedLlmConfig(BaseModel):
    model_config = ConfigDict(frozen=True)

    provider: str | None = None
    base_url: str | None = None
    fast_model: str | None = None
    reasoning_model: str | None = None
    api_key: str | None = None


class ResolvedNotificationConfig(BaseModel):
    model_config = ConfigDict(frozen=True)

    provider: str = "slack"
    webhook_url: str | None = None


class ResolvedSandboxConfig(BaseModel):
    """Effective sandbox image/profile, or an auto-detection instruction."""

    model_config = ConfigDict(frozen=True)

    profile_id: UUID | None = None
    generation_mode: str = "auto_repo"
    ecosystem: str | None = None
    base_image: str | None = None
    package_manager: str | None = None
    system_packages: list[str] = Field(default_factory=list)
    language_packages: list[str] = Field(default_factory=list)
    manifest_files: dict[str, str] = Field(default_factory=dict)
    manifest_hash: str | None = None
    default_test_command: str | None = None
    memory_limit_mb: int = 512
    timeout_seconds: int = 30
    cached_image_tag: str | None = None
    auto_detect: bool = True
    source: Literal["database", "auto_detect"] = "auto_detect"


class ResolvedProjectConfig(BaseModel):
    """Effective project config plus per-domain provenance."""

    model_config = ConfigDict(frozen=True)

    project_id: UUID | None = None
    workspace_id: UUID | None = None
    repo_url: str = ""
    default_branch: str = "main"
    service_name: str | None = None
    branch_prefix: str = "fix/verifix-"
    confidence_threshold: float = 0.85
    test_command_override: str | None = None
    auto_remediate: bool = True
    # True for a seeded demo tenant: pull requests are previewed locally
    # instead of being opened on GitHub (see ``settings.demo_open_real_pr``).
    is_demo: bool = False

    vcs: ResolvedVcsConfig = Field(default_factory=ResolvedVcsConfig)
    observability: ResolvedObservabilityConfig = Field(default_factory=ResolvedObservabilityConfig)
    llm: ResolvedLlmConfig = Field(default_factory=ResolvedLlmConfig)
    notification: ResolvedNotificationConfig = Field(default_factory=ResolvedNotificationConfig)
    sandbox: ResolvedSandboxConfig = Field(default_factory=ResolvedSandboxConfig)
    sources: dict[str, ConfigSource] = Field(default_factory=dict)

    @model_validator(mode="before")
    @classmethod
    def _coerce_legacy_flat_fields(cls, data: Any) -> Any:
        if not isinstance(data, dict):
            return data
        updated = dict(data)

        if "github_token" in updated:
            vcs = dict(updated.get("vcs") or {})
            vcs.setdefault("token", updated.pop("github_token"))
            updated["vcs"] = vcs

        obs_keys = {
            "observability_provider": "provider",
            "observability_api_url": "api_url",
            "observability_token": "api_token",
            "webhook_secret": "webhook_secret",
        }
        if any(k in updated for k in obs_keys):
            obs = dict(updated.get("observability") or {})
            for old_key, new_key in obs_keys.items():
                if old_key in updated:
                    obs.setdefault(new_key, updated.pop(old_key))
            updated["observability"] = obs

        llm_keys = {
            "llm_provider": "provider",
            "llm_api_key": "api_key",
        }
        if any(k in updated for k in llm_keys) or "llm_model" in updated:
            llm = dict(updated.get("llm") or {})
            for old_key, new_key in llm_keys.items():
                if old_key in updated:
                    llm.setdefault(new_key, updated.pop(old_key))
            if "llm_model" in updated:
                model_val = updated.pop("llm_model")
                llm.setdefault("reasoning_model", model_val)
                llm.setdefault("fast_model", model_val)
            updated["llm"] = llm

        return updated

    # Backward-compatible read-only accessors for Phase 3 agents/tests.
    @property
    def github_token(self) -> str | None:
        return self.vcs.token

    @property
    def observability_provider(self) -> str:
        return self.observability.provider

    @property
    def observability_api_url(self) -> str | None:
        return self.observability.api_url

    @property
    def observability_token(self) -> str | None:
        return self.observability.api_token

    @property
    def webhook_secret(self) -> str | None:
        return self.observability.webhook_secret

    @property
    def llm_provider(self) -> str | None:
        return self.llm.provider

    @property
    def llm_model(self) -> str | None:
        return self.llm.reasoning_model or self.llm.fast_model

    @property
    def llm_api_key(self) -> str | None:
        return self.llm.api_key


def _secret(value: SecretStr | None) -> str | None:
    if value is None:
        return None
    raw = value.get_secret_value()
    return raw or None


def _decrypt(field: str, ciphertext: str | None) -> str | None:
    if not ciphertext:
        return None
    try:
        decrypted = decrypt_secret(ciphertext)
    except SecretDecryptionError as exc:
        raise ConfigResolutionError(f"{field}: {exc}") from exc
    return decrypted or None


def _resolve_vcs(
    record: VcsIntegration | None,
    settings: Settings,
    sources: dict[str, ConfigSource],
) -> ResolvedVcsConfig:
    if record is not None:
        sources["vcs"] = "database"
        return ResolvedVcsConfig(
            provider=record.provider or "github",
            api_url=record.api_url or settings.github_api_url or "https://api.github.com",
            token=_decrypt("vcs.token", record.encrypted_token),
            auth_mode=record.auth_mode or "manual_pat",
            installation_id=record.installation_id,
        )
    env_token = _secret(settings.github_token)
    sources["vcs"] = "env" if env_token else "none"
    return ResolvedVcsConfig(
        provider="github",
        api_url=settings.github_api_url or "https://api.github.com",
        token=env_token,
    )


def _resolve_observability(
    record: ObservabilityIntegration | None,
    project_slug: str | None,
    settings: Settings,
    sources: dict[str, ConfigSource],
) -> ResolvedObservabilityConfig:
    if record is not None:
        sources["observability"] = "database"
        return ResolvedObservabilityConfig(
            provider=record.provider or "sentry",
            api_url=record.api_url or None,
            logs_url=record.logs_url or None,
            org_slug=record.org_slug or None,
            project_slug=project_slug or settings.observability_project_slug or None,
            api_token=_decrypt("observability.api_token", record.encrypted_api_token),
            webhook_secret=_decrypt(
                "observability.webhook_secret", record.encrypted_webhook_secret
            ),
            auth_mode=record.auth_mode or "manual_token",
            installation_uuid=record.installation_uuid,
        )
    env_token = _secret(settings.observability_token)
    env_api_url = settings.observability_api_url or None
    env_logs_url = settings.observability_logs_url or None
    env_webhook = settings.webhook_api_key or None
    has_env = bool(env_token or env_api_url or env_logs_url or env_webhook)
    sources["observability"] = "env" if has_env else "none"
    return ResolvedObservabilityConfig(
        provider=settings.observability_provider or "sentry",
        api_url=env_api_url,
        logs_url=env_logs_url,
        org_slug=settings.observability_org_slug or None,
        project_slug=project_slug or settings.observability_project_slug or None,
        api_token=env_token,
        webhook_secret=env_webhook,
    )


async def _resolve_vcs_with_tokens(
    record: VcsIntegration | None,
    settings: Settings,
    sources: dict[str, ConfigSource],
    redis: Any | None = None,
) -> ResolvedVcsConfig:
    """Resolve the VCS domain, minting a GitHub App token when the mode needs one."""
    if record is None:
        return _resolve_vcs(None, settings, sources)

    sources["vcs"] = "database"
    token: str | None = None
    if record.auth_mode == "github_app" and record.installation_id is not None:
        service = GitHubAppService(settings=settings, redis_client=redis)
        try:
            token = await service.get_installation_token(record.installation_id)
        except GitHubAppError as exc:
            raise ConfigResolutionError(f"vcs.token: {exc}") from exc
        finally:
            await service.aclose()
    else:
        token = _decrypt("vcs.token", record.encrypted_token)

    return ResolvedVcsConfig(
        provider=record.provider or "github",
        api_url=record.api_url or settings.github_api_url or "https://api.github.com",
        token=token,
        auth_mode=record.auth_mode or "manual_pat",
        installation_id=record.installation_id,
    )


async def _resolve_observability_with_tokens(
    record: ObservabilityIntegration | None,
    project_slug: str | None,
    settings: Settings,
    sources: dict[str, ConfigSource],
    db: AsyncSession | None = None,
) -> ResolvedObservabilityConfig:
    """Resolve the observability domain, refreshing the Sentry token when needed."""
    if record is None:
        return _resolve_observability(None, project_slug, settings, sources)

    sources["observability"] = "database"
    api_token: str | None = None
    if record.auth_mode == "sentry_app":
        if db is None:
            raise ConfigResolutionError(
                "observability.api_token: a database session is required "
                "to refresh the Sentry token"
            )
        try:
            api_token = await get_valid_sentry_token(db, record)
        except SentryAppError as exc:
            raise ConfigResolutionError(f"observability.api_token: {exc}") from exc
    else:
        api_token = _decrypt("observability.api_token", record.encrypted_api_token)

    return ResolvedObservabilityConfig(
        provider=record.provider or "sentry",
        api_url=record.api_url or None,
        logs_url=record.logs_url or None,
        org_slug=record.org_slug or None,
        project_slug=project_slug or settings.observability_project_slug or None,
        api_token=api_token,
        webhook_secret=_decrypt(
            "observability.webhook_secret", record.encrypted_webhook_secret
        ),
        auth_mode=record.auth_mode or "manual_token",
        installation_uuid=record.installation_uuid,
    )


def _resolve_llm(
    record: LlmIntegration | None,
    settings: Settings,
    sources: dict[str, ConfigSource],
) -> ResolvedLlmConfig:
    if record is not None:
        sources["llm"] = "database"
        return ResolvedLlmConfig(
            provider=record.provider or None,
            base_url=record.base_url or None,
            fast_model=record.fast_model or None,
            reasoning_model=record.reasoning_model or None,
            api_key=_decrypt("llm.api_key", record.encrypted_api_key),
        )
    env_provider = settings.llm_provider or None
    env_fast = settings.llm_fast_model or settings.llm_model or None
    env_reasoning = settings.llm_reasoning_model or settings.llm_model or None
    env_key = _secret(settings.llm_api_key)
    env_base = settings.llm_api_base or None
    has_env = bool(env_provider or env_fast or env_reasoning or env_key)
    sources["llm"] = "env" if has_env else "none"
    return ResolvedLlmConfig(
        provider=env_provider,
        base_url=env_base,
        fast_model=env_fast,
        reasoning_model=env_reasoning,
        api_key=env_key,
    )


def _resolve_notification(
    record: NotificationIntegration | None,
    settings: Settings,
    sources: dict[str, ConfigSource],
) -> ResolvedNotificationConfig:
    if record is not None:
        sources["notification"] = "database"
        return ResolvedNotificationConfig(
            provider=record.provider or "slack",
            webhook_url=_decrypt("notification.webhook_url", record.encrypted_webhook_url),
        )
    env_webhook = _secret(settings.notification_webhook_url)
    sources["notification"] = "env" if env_webhook else "none"
    return ResolvedNotificationConfig(
        provider=settings.notification_provider or "slack",
        webhook_url=env_webhook,
    )


def _resolve_project_sandbox(project: Project) -> ResolvedSandboxConfig:
    if "sandbox_profile" in sa_inspect(project).unloaded:
        return ResolvedSandboxConfig()
    return _resolve_sandbox(project.sandbox_profile)


def _resolve_sandbox(record: SandboxProfile | None) -> ResolvedSandboxConfig:
    if record is None:
        return ResolvedSandboxConfig()
    return ResolvedSandboxConfig(
        profile_id=record.id,
        generation_mode=record.generation_mode or "auto_repo",
        ecosystem=record.ecosystem,
        base_image=record.base_image,
        package_manager=record.package_manager,
        system_packages=list(record.system_packages or []),
        language_packages=list(record.language_packages or []),
        manifest_files=dict(record.manifest_files or {}),
        manifest_hash=record.manifest_hash or None,
        default_test_command=record.default_test_command,
        memory_limit_mb=record.memory_limit_mb,
        timeout_seconds=record.timeout_seconds,
        cached_image_tag=record.cached_image_tag,
        auto_detect=False,
        source="database",
    )


async def resolve_project_record(
    project: Project,
    settings: Settings | None = None,
    *,
    db: AsyncSession | None = None,
    redis: Any | None = None,
) -> ResolvedProjectConfig:
    """Resolve one loaded Project hub record, filling unset spokes from .env."""
    effective = settings or get_settings()
    sources: dict[str, ConfigSource] = {"project": "database"}
    return ResolvedProjectConfig(
        project_id=project.id,
        workspace_id=project.workspace_id,
        repo_url=project.repo_url or effective.default_repo_url,
        default_branch=project.default_branch or effective.github_pr_base_branch or "main",
        service_name=project.service_name,
        branch_prefix=project.branch_prefix or "fix/verifix-",
        confidence_threshold=project.confidence_threshold
        if project.confidence_threshold is not None
        else effective.pr_confidence_threshold,
        test_command_override=project.test_command_override,
        auto_remediate=project.auto_remediate,
        is_demo=project.is_demo or await _workspace_is_demo(db, project.workspace_id),
        vcs=await _resolve_vcs_with_tokens(
            project.vcs_integration, effective, sources, redis
        ),
        observability=await _resolve_observability_with_tokens(
            project.observability_integration,
            project.observability_project_slug,
            effective,
            sources,
            db,
        ),
        llm=_resolve_llm(project.llm_integration, effective, sources),
        notification=_resolve_notification(project.notification_integration, effective, sources),
        sandbox=_resolve_project_sandbox(project),
        sources=sources,
    )


async def _workspace_is_demo(db: AsyncSession | None, workspace_id: UUID | None) -> bool:
    """True when the project belongs to a demo workspace."""
    if db is None or workspace_id is None:
        return False
    workspace = await db.get(Workspace, workspace_id)
    return bool(workspace is not None and workspace.is_demo)


def resolve_env_fallback(
    settings: Settings | None = None,
    repo_url: str | None = None,
    service_name: str | None = None,
) -> ResolvedProjectConfig:
    """Resolve configuration purely from environment settings."""
    effective = settings or get_settings()
    sources: dict[str, ConfigSource] = {
        "project": "env" if effective.default_repo_url else "none",
    }
    return ResolvedProjectConfig(
        project_id=None,
        repo_url=repo_url or effective.default_repo_url,
        default_branch=effective.github_pr_base_branch or "main",
        service_name=service_name,
        branch_prefix="fix/verifix-",
        confidence_threshold=effective.pr_confidence_threshold,
        test_command_override=None,
        auto_remediate=True,
        vcs=_resolve_vcs(None, effective, sources),
        observability=_resolve_observability(None, None, effective, sources),
        llm=_resolve_llm(None, effective, sources),
        notification=_resolve_notification(None, effective, sources),
        sandbox=ResolvedSandboxConfig(),
        sources=sources,
    )


async def resolve_project_config(
    db: AsyncSession,
    repo_url: str | None = None,
    settings: Settings | None = None,
    *,
    service_name: str | None = None,
    workspace_id: UUID | None = None,
    redis: Any | None = None,
) -> ResolvedProjectConfig:
    """Load an active Project hub and resolve all 4 integration domains."""
    effective = settings or get_settings()
    base_stmt = (
        select(Project)
        .where(Project.is_active.is_(True))
        .options(
            selectinload(Project.vcs_integration),
            selectinload(Project.observability_integration),
            selectinload(Project.llm_integration),
            selectinload(Project.notification_integration),
            selectinload(Project.sandbox_profile),
        )
    )
    if workspace_id is not None:
        base_stmt = base_stmt.where(Project.workspace_id == workspace_id)

    project: Project | None = None
    normalized_repo: str | None = None

    if repo_url:
        try:
            normalized_repo = normalize_repo_slug(repo_url)
        except RepoUrlError as exc:
            raise ConfigResolutionError(str(exc)) from exc
        result = await db.execute(base_stmt.where(Project.repo_url == normalized_repo).limit(1))
        project = result.scalar_one_or_none()

    if project is None and service_name:
        result = await db.execute(base_stmt.where(Project.service_name == service_name).limit(1))
        project = result.scalar_one_or_none()

    if project is None and not repo_url and not service_name:
        result = await db.execute(
            base_stmt.order_by(Project.created_at.asc(), Project.id.asc()).limit(1)
        )
        project = result.scalar_one_or_none()

    if project is None:
        fallback = resolve_env_fallback(
            effective,
            repo_url=normalized_repo or repo_url or None,
            service_name=service_name,
        )
        if await _workspace_is_demo(db, workspace_id):
            return fallback.model_copy(update={"workspace_id": workspace_id, "is_demo": True})
        return fallback

    return await resolve_project_record(project, effective, db=db, redis=redis)
