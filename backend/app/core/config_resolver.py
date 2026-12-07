"""Hybrid integration configuration: encrypted PostgreSQL first, .env fallback."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, SecretStr
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings, get_settings
from app.core.repo import RepoUrlError, normalize_repo_slug
from app.core.security import SecretDecryptionError, decrypt_secret
from app.models import ProjectIntegration

ConfigSource = Literal["database", "env"]


class ConfigResolutionError(RuntimeError):
    """Raised when project configuration cannot be resolved safely."""


class ResolvedProjectConfig(BaseModel):
    """Effective project config plus per-field provenance."""

    model_config = ConfigDict(frozen=True)

    repo_url: str = ""
    default_branch: str = "main"
    github_token: str | None = None
    observability_provider: str = "sentry"
    observability_api_url: str | None = None
    observability_token: str | None = None
    webhook_secret: str | None = None
    llm_provider: str | None = None
    llm_model: str | None = None
    llm_api_key: str | None = None
    sources: dict[str, ConfigSource] = Field(default_factory=dict)


def _secret(value: SecretStr | None) -> str | None:
    return value.get_secret_value() if value is not None else None


def _plain(
    field: str,
    db_value: str | None,
    env_value: str | None,
    sources: dict[str, ConfigSource],
) -> str | None:
    if db_value:
        sources[field] = "database"
        return db_value
    sources[field] = "env"
    return env_value


def _secret_value(
    field: str,
    encrypted_db_value: str | None,
    env_value: str | None,
    sources: dict[str, ConfigSource],
) -> str | None:
    if encrypted_db_value:
        try:
            decrypted = decrypt_secret(encrypted_db_value)
        except SecretDecryptionError as exc:
            raise ConfigResolutionError(f"{field}: {exc}") from exc
        if decrypted:
            sources[field] = "database"
            return decrypted
    sources[field] = "env"
    return env_value


def resolve_integration_record(
    record: ProjectIntegration,
    settings: Settings,
) -> ResolvedProjectConfig:
    """Resolve one database record, filling gaps from environment settings."""
    sources: dict[str, ConfigSource] = {}

    repo_url = _plain("repo_url", record.repo_url, settings.default_repo_url, sources) or ""
    default_branch = _plain(
        "default_branch",
        record.default_branch,
        settings.github_pr_base_branch or "main",
        sources,
    ) or "main"
    github_token = _secret_value(
        "github_token",
        record.encrypted_github_token,
        _secret(settings.github_token),
        sources,
    )
    observability_provider = _plain(
        "observability_provider",
        record.observability_provider,
        settings.observability_provider or "sentry",
        sources,
    ) or "sentry"
    observability_api_url = _plain(
        "observability_api_url",
        record.observability_api_url,
        settings.observability_api_url or None,
        sources,
    )
    observability_token = _secret_value(
        "observability_token",
        record.encrypted_observability_token,
        _secret(settings.observability_token),
        sources,
    )
    webhook_secret = _secret_value(
        "webhook_secret",
        record.encrypted_webhook_secret,
        settings.webhook_api_key,
        sources,
    )
    llm_provider = _plain(
        "llm_provider",
        record.llm_provider,
        settings.llm_provider,
        sources,
    )
    llm_model = _plain(
        "llm_model",
        record.llm_model,
        settings.llm_model,
        sources,
    )
    llm_api_key = _secret_value(
        "llm_api_key",
        record.encrypted_llm_api_key,
        _secret(settings.llm_api_key),
        sources,
    )

    return ResolvedProjectConfig(
        repo_url=repo_url,
        default_branch=default_branch,
        github_token=github_token,
        observability_provider=observability_provider,
        observability_api_url=observability_api_url,
        observability_token=observability_token,
        webhook_secret=webhook_secret,
        llm_provider=llm_provider,
        llm_model=llm_model,
        llm_api_key=llm_api_key,
        sources=sources,
    )


def _resolve_from_env(
    settings: Settings,
    repo_url: str | None = None,
) -> ResolvedProjectConfig:
    sources: dict[str, ConfigSource] = {
        "repo_url": "env",
        "default_branch": "env",
        "github_token": "env",
        "observability_provider": "env",
        "observability_api_url": "env",
        "observability_token": "env",
        "webhook_secret": "env",
        "llm_provider": "env",
        "llm_model": "env",
        "llm_api_key": "env",
    }
    return ResolvedProjectConfig(
        repo_url=repo_url or settings.default_repo_url,
        default_branch=settings.github_pr_base_branch or "main",
        github_token=_secret(settings.github_token),
        observability_provider=settings.observability_provider or "sentry",
        observability_api_url=settings.observability_api_url or None,
        observability_token=_secret(settings.observability_token),
        webhook_secret=settings.webhook_api_key,
        llm_provider=settings.llm_provider,
        llm_model=settings.llm_model,
        llm_api_key=_secret(settings.llm_api_key),
        sources=sources,
    )


async def resolve_project_config(
    db: AsyncSession,
    repo_url: str | None = None,
    settings: Settings | None = None,
) -> ResolvedProjectConfig:
    """Resolve active DB integration by repo, else first active, else .env."""
    settings = settings or get_settings()
    slug: str | None = None
    if repo_url:
        try:
            slug = normalize_repo_slug(repo_url)
        except RepoUrlError as exc:
            raise ConfigResolutionError(str(exc)) from exc

    statement = (
        select(ProjectIntegration)
        .where(ProjectIntegration.is_active.is_(True))
        .order_by(
            ProjectIntegration.created_at.asc(), ProjectIntegration.id.asc()
        )
    )
    if slug is not None:
        record = await db.scalar(
            statement.where(ProjectIntegration.repo_url == slug).limit(1)
        )
        if record is not None:
            return resolve_integration_record(record, settings)

    record = await db.scalar(statement.limit(1))
    if record is None:
        return _resolve_from_env(settings, slug)
    return resolve_integration_record(record, settings)
