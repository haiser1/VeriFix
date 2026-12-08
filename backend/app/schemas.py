from datetime import datetime
from typing import Any, Literal
from urllib.parse import urlsplit
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.core.repo import RepoUrlError, normalize_repo_slug


class Frame(BaseModel):
    filename: str
    function: str
    lineno: int | None = None
    in_app: bool = True
    context_line: str | None = None


class IncidentDraft(BaseModel):
    """Normalized, already-scrubbed representation of an incoming error event."""

    source: Literal["sentry", "otel"]
    exception_type: str
    error_summary: str
    stack_trace: str
    frames: list[Frame] = Field(default_factory=list)
    trace_id: str | None = None
    service_name: str = "unknown"
    environment: str = "unknown"
    culprit: str = ""
    occurred_at: datetime | None = None


class IncidentRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    incident_id: str
    fingerprint: str
    source: str
    service_name: str
    environment: str
    exception_type: str
    error_summary: str
    stack_trace: str
    top_frames: list[dict[str, Any]]
    trace_id: str | None
    repo_url: str
    base_commit: str
    occurrence_count: int
    status: str
    created_at: datetime
    updated_at: datetime
    last_seen_at: datetime


class IncidentListResponse(BaseModel):
    items: list[IncidentRead]
    total: int


class IngestResponse(BaseModel):
    status: Literal["accepted", "duplicate"]
    incident_id: str
    fingerprint: str
    occurrence_count: int


class HealthResponse(BaseModel):
    status: Literal["ok", "degraded"]
    database: str
    redis: str


class IntegrationCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=128)
    repo_url: str
    default_branch: str = Field(default="main", min_length=1, max_length=128)
    is_active: bool = True
    github_token: str | None = None
    observability_provider: Literal["sentry", "otel"] = "sentry"
    observability_api_url: str | None = None
    observability_token: str | None = None
    webhook_secret: str | None = None
    llm_provider: str | None = Field(default=None, max_length=64)
    llm_model: str | None = Field(default=None, max_length=128)
    llm_api_key: str | None = None

    @field_validator("repo_url")
    @classmethod
    def _validate_repo_url(cls, value: str) -> str:
        try:
            return normalize_repo_slug(value)
        except RepoUrlError as exc:
            raise ValueError(str(exc)) from exc

    @field_validator("observability_api_url")
    @classmethod
    def _validate_observability_url(cls, value: str | None) -> str | None:
        return _validate_http_url(value)


class IntegrationUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str | None = Field(default=None, min_length=1, max_length=128)
    repo_url: str | None = None
    default_branch: str | None = Field(default=None, min_length=1, max_length=128)
    is_active: bool | None = None
    github_token: str | None = None
    observability_provider: Literal["sentry", "otel"] | None = None
    observability_api_url: str | None = None
    observability_token: str | None = None
    webhook_secret: str | None = None
    llm_provider: str | None = Field(default=None, max_length=64)
    llm_model: str | None = Field(default=None, max_length=128)
    llm_api_key: str | None = None

    @field_validator("repo_url")
    @classmethod
    def _validate_repo_url(cls, value: str | None) -> str | None:
        if value is None:
            return None
        try:
            return normalize_repo_slug(value)
        except RepoUrlError as exc:
            raise ValueError(str(exc)) from exc

    @field_validator("observability_api_url")
    @classmethod
    def _validate_observability_url(cls, value: str | None) -> str | None:
        return _validate_http_url(value)


class IntegrationRead(BaseModel):
    id: UUID
    name: str
    repo_url: str
    default_branch: str
    is_active: bool
    github_token: str | None
    observability_provider: Literal["sentry", "otel"]
    observability_api_url: str | None
    observability_token: str | None
    webhook_secret: str | None
    llm_provider: str | None
    llm_model: str | None
    llm_api_key: str | None
    sources: dict[str, Literal["database", "env"]]


class IntegrationTestRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    integration_id: UUID | None = None
    repo_url: str | None = None
    github_token: str | None = None
    observability_api_url: str | None = None
    observability_token: str | None = None

    @field_validator("repo_url")
    @classmethod
    def _validate_repo_url(cls, value: str | None) -> str | None:
        if value is None:
            return None
        try:
            return normalize_repo_slug(value)
        except RepoUrlError as exc:
            raise ValueError(str(exc)) from exc

    @field_validator("observability_api_url")
    @classmethod
    def _validate_observability_url(cls, value: str | None) -> str | None:
        return _validate_http_url(value)


class IntegrationTestResponse(BaseModel):
    repo_url: str | None
    github_ok: bool
    github_status_code: int | None = None
    github_message: str
    observability_ok: bool | None = None
    observability_status_code: int | None = None
    observability_message: str
    sources: dict[str, Literal["database", "env"]]


def _validate_http_url(value: str | None) -> str | None:
    if value is None or value == "":
        return value
    parsed = urlsplit(value)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        raise ValueError("URL must be an absolute http(s) URL")
    return value
