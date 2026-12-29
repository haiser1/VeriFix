from datetime import datetime
from typing import Any, Literal
from urllib.parse import urlsplit
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.core.repo import RepoUrlError, normalize_repo_slug
from app.schemas.sandbox import (
    SandboxPresetResponse as SandboxPresetResponse,
)
from app.schemas.sandbox import (
    SandboxProfileCreate as SandboxProfileCreate,
)
from app.schemas.sandbox import (
    SandboxProfileResponse as SandboxProfileResponse,
)
from app.schemas.sandbox import (
    SandboxProfileUpdate as SandboxProfileUpdate,
)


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
    workspace_id: UUID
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
    failure_reason: str = ""
    last_run_id: str | None = None
    created_at: datetime
    updated_at: datetime
    last_seen_at: datetime


class IncidentListResponse(BaseModel):
    items: list[IncidentRead]
    total: int


class RemediationStartResponse(BaseModel):
    incident_id: str
    run_id: str | None = None
    status: Literal["queued", "pausing", "paused"]
    message: str


class RemediationRunRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    run_id: str
    incident_id: str
    thread_id: str
    status: str
    attempt_count: int
    confidence_score: float
    pr_url: str | None
    pr_mode: Literal["real", "simulated"] = "real"
    pr_title: str | None = None
    pr_body: str | None = None
    is_draft: bool = False
    showcase_pr_url: str | None = None
    branch_name: str | None
    failure_reason: str
    event_count: int
    queue_max_concurrent: int | None = None
    created_at: datetime
    started_at: datetime | None
    finished_at: datetime | None
    updated_at: datetime


class RemediationRunListResponse(BaseModel):
    items: list[RemediationRunRead]
    total: int


def remediation_run_read(
    run: Any,
    *,
    showcase_pr_url: str | None = None,
    queue_max_concurrent: int | None = None,
) -> RemediationRunRead:
    """Serialize a run with demo showcase and queue context."""
    data = RemediationRunRead.model_validate(run)
    updates: dict[str, Any] = {}
    if data.pr_mode == "simulated" and showcase_pr_url:
        updates["showcase_pr_url"] = showcase_pr_url
    if queue_max_concurrent is not None:
        updates["queue_max_concurrent"] = queue_max_concurrent
    return data.model_copy(update=updates) if updates else data


class RemediationEventRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    event_id: str
    run_id: str
    incident_id: str
    node: str
    event_type: str
    message: str
    attempt: int
    duration_ms: int | None
    data: dict[str, Any]
    timestamp: datetime


class IncidentTraceResponse(BaseModel):
    incident_id: str
    run_id: str | None
    events: list[RemediationEventRead]


class IngestResponse(BaseModel):
    status: Literal["accepted", "duplicate"]
    incident_id: str
    fingerprint: str
    occurrence_count: int


class HealthResponse(BaseModel):
    status: Literal["ok", "degraded"]
    database: str
    redis: str


def _validate_http_url(value: str | None) -> str | None:
    if value is None or value == "":
        return value
    parsed = urlsplit(value)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        raise ValueError("URL must be an absolute http(s) URL")
    return value


class _StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


# ---------------------------------------------------------------------------
# 1. VCS Integration
# ---------------------------------------------------------------------------


class VcsIntegrationCreate(_StrictModel):
    name: str = Field(min_length=1, max_length=128)
    provider: str = Field(default="github", min_length=1, max_length=32)
    api_url: str = Field(default="https://api.github.com", max_length=512)
    token: str = Field(min_length=1)

    @field_validator("api_url")
    @classmethod
    def _check_api_url(cls, value: str) -> str:
        validated = _validate_http_url(value)
        if not validated:
            raise ValueError("api_url must not be empty")
        return validated.rstrip("/")


class VcsIntegrationUpdate(_StrictModel):
    name: str | None = Field(default=None, min_length=1, max_length=128)
    provider: str | None = Field(default=None, min_length=1, max_length=32)
    api_url: str | None = Field(default=None, max_length=512)
    token: str | None = None

    @field_validator("api_url")
    @classmethod
    def _check_api_url(cls, value: str | None) -> str | None:
        if value is None:
            return None
        validated = _validate_http_url(value)
        return validated.rstrip("/") if validated else None


class VcsIntegrationRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    workspace_id: UUID
    name: str
    provider: str
    api_url: str
    auth_mode: str = "github_app"
    installation_id: int | None = None
    account_login: str | None = None
    account_type: str | None = None
    token_hint: str | None
    last_tested_at: datetime | None
    last_test_status: str | None
    created_at: datetime
    updated_at: datetime


# ---------------------------------------------------------------------------
# 2. Observability Integration
# ---------------------------------------------------------------------------


class ObservabilityIntegrationCreate(_StrictModel):
    name: str = Field(min_length=1, max_length=128)
    provider: str = Field(default="sentry", min_length=1, max_length=32)
    api_url: str | None = Field(default=None, max_length=512)
    logs_url: str | None = Field(default=None, max_length=512)
    org_slug: str | None = Field(default=None, max_length=128)
    api_token: str | None = None
    webhook_secret: str | None = None

    @field_validator("api_url", "logs_url")
    @classmethod
    def _check_urls(cls, value: str | None) -> str | None:
        return _validate_http_url(value)


class ObservabilityIntegrationUpdate(_StrictModel):
    name: str | None = Field(default=None, min_length=1, max_length=128)
    provider: str | None = Field(default=None, min_length=1, max_length=32)
    api_url: str | None = Field(default=None, max_length=512)
    logs_url: str | None = Field(default=None, max_length=512)
    org_slug: str | None = Field(default=None, max_length=128)
    api_token: str | None = None
    webhook_secret: str | None = None

    @field_validator("api_url", "logs_url")
    @classmethod
    def _check_urls(cls, value: str | None) -> str | None:
        return _validate_http_url(value)


class ObservabilityIntegrationRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    workspace_id: UUID
    name: str
    provider: str
    api_url: str | None
    logs_url: str | None
    org_slug: str | None
    auth_mode: str = "sentry_app"
    installation_uuid: str | None = None
    token_expires_at: datetime | None = None
    token_hint: str | None
    has_webhook_secret: bool = False
    last_tested_at: datetime | None
    last_test_status: str | None
    created_at: datetime
    updated_at: datetime


# ---------------------------------------------------------------------------
# 3. LLM Integration
# ---------------------------------------------------------------------------


class LlmIntegrationCreate(_StrictModel):
    name: str = Field(min_length=1, max_length=128)
    provider: str = Field(min_length=1, max_length=32)
    base_url: str | None = Field(default=None, max_length=512)
    fast_model: str = Field(default="", max_length=128)
    reasoning_model: str = Field(default="", max_length=128)
    api_key: str = ""

    @field_validator("base_url")
    @classmethod
    def _check_base_url(cls, value: str | None) -> str | None:
        return _validate_http_url(value)


class LlmIntegrationUpdate(_StrictModel):
    name: str | None = Field(default=None, min_length=1, max_length=128)
    provider: str | None = Field(default=None, min_length=1, max_length=32)
    base_url: str | None = Field(default=None, max_length=512)
    fast_model: str | None = Field(default=None, max_length=128)
    reasoning_model: str | None = Field(default=None, max_length=128)
    api_key: str | None = None

    @field_validator("base_url")
    @classmethod
    def _check_base_url(cls, value: str | None) -> str | None:
        return _validate_http_url(value)


class LlmIntegrationRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    workspace_id: UUID
    name: str
    provider: str
    base_url: str | None
    fast_model: str
    reasoning_model: str
    api_key_hint: str | None
    last_tested_at: datetime | None
    last_test_status: str | None
    created_at: datetime
    updated_at: datetime


# ---------------------------------------------------------------------------
# 4. Notification Integration
# ---------------------------------------------------------------------------


class NotificationIntegrationCreate(_StrictModel):
    name: str = Field(min_length=1, max_length=128)
    provider: str = Field(default="slack", min_length=1, max_length=32)
    webhook_url: str = Field(min_length=1)

    @field_validator("webhook_url")
    @classmethod
    def _check_webhook_url(cls, value: str) -> str:
        validated = _validate_http_url(value)
        if not validated:
            raise ValueError("webhook_url must not be empty")
        return validated


class NotificationIntegrationUpdate(_StrictModel):
    name: str | None = Field(default=None, min_length=1, max_length=128)
    provider: str | None = Field(default=None, min_length=1, max_length=32)
    webhook_url: str | None = None

    @field_validator("webhook_url")
    @classmethod
    def _check_webhook_url(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return _validate_http_url(value)


class NotificationIntegrationRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    workspace_id: UUID
    name: str
    provider: str
    webhook_hint: str | None
    last_tested_at: datetime | None
    last_test_status: str | None
    created_at: datetime


# ---------------------------------------------------------------------------
# 5. Project Hub & Connection Test
# ---------------------------------------------------------------------------


class ProjectCreate(_StrictModel):
    name: str = Field(min_length=1, max_length=128)
    repo_url: str | None = None
    default_branch: str = Field(default="main", min_length=1, max_length=128)
    service_name: str | None = Field(default=None, max_length=128)
    observability_project_slug: str | None = Field(default=None, max_length=255)
    vcs_integration_id: UUID | None = None
    observability_integration_id: UUID | None = None
    llm_integration_id: UUID | None = None
    notification_integration_id: UUID | None = None
    sandbox_profile_id: UUID | None = None
    branch_prefix: str = Field(default="fix/verifix-", min_length=1, max_length=128)
    confidence_threshold: float = Field(default=0.85, ge=0.0, le=1.0)
    test_command_override: str | None = Field(default=None, max_length=1024)
    auto_remediate: bool = True
    is_active: bool = True

    @field_validator("repo_url")
    @classmethod
    def _validate_repo_url(cls, value: str | None) -> str | None:
        if value is None or not value.strip():
            return None
        try:
            return normalize_repo_slug(value.strip())
        except RepoUrlError as exc:
            raise ValueError(str(exc)) from exc


class ProjectUpdate(_StrictModel):
    name: str | None = Field(default=None, min_length=1, max_length=128)
    repo_url: str | None = None
    default_branch: str | None = Field(default=None, min_length=1, max_length=128)
    service_name: str | None = Field(default=None, max_length=128)
    observability_project_slug: str | None = Field(default=None, max_length=255)
    vcs_integration_id: UUID | None = None
    observability_integration_id: UUID | None = None
    llm_integration_id: UUID | None = None
    notification_integration_id: UUID | None = None
    sandbox_profile_id: UUID | None = None
    branch_prefix: str | None = Field(default=None, min_length=1, max_length=128)
    confidence_threshold: float | None = Field(default=None, ge=0.0, le=1.0)
    test_command_override: str | None = Field(default=None, max_length=1024)
    auto_remediate: bool | None = None
    is_active: bool | None = None

    @field_validator("repo_url")
    @classmethod
    def _validate_repo_url(cls, value: str | None) -> str | None:
        if value is None or not value.strip():
            return None
        try:
            return normalize_repo_slug(value.strip())
        except RepoUrlError as exc:
            raise ValueError(str(exc)) from exc


class ProjectRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    workspace_id: UUID
    name: str
    repo_url: str | None
    default_branch: str
    service_name: str | None
    observability_project_slug: str | None
    vcs_integration_id: UUID | None
    observability_integration_id: UUID | None
    llm_integration_id: UUID | None
    notification_integration_id: UUID | None
    sandbox_profile_id: UUID | None
    branch_prefix: str
    confidence_threshold: float
    test_command_override: str | None
    auto_remediate: bool
    is_active: bool
    is_demo: bool = False
    created_at: datetime
    updated_at: datetime


class IntegrationTestResponse(BaseModel):
    category: Literal["vcs", "observability", "llm", "notifications"]
    integration_id: UUID
    ok: bool
    status_code: int | None = None
    message: str
    last_tested_at: datetime | None = None
    last_test_status: str | None = None


class ProjectResolvedStatusRead(BaseModel):
    project_id: UUID
    repo_url: str
    service_name: str | None
    default_branch: str
    branch_prefix: str
    confidence_threshold: float
    sources: dict[str, Literal["database", "env", "none"]]
    vcs_configured: bool
    observability_configured: bool
    llm_configured: bool
    notification_configured: bool
    vcs_provider: str
    observability_provider: str
    llm_provider: str | None
    llm_fast_model: str | None
    llm_reasoning_model: str | None
    notification_provider: str


# ---------------------------------------------------------------------------
# 6. Phase 4 HITL & demo trigger
# ---------------------------------------------------------------------------


class HitlDecisionRequest(_StrictModel):
    run_id: str | None = Field(default=None, max_length=32)
    reason: str = Field(default="", max_length=2000)


class HitlDecisionResponse(BaseModel):
    incident_id: str
    run_id: str
    decision: Literal["approved", "rejected"]
    status: str
    pr_url: str | None
    pr_mode: Literal["real", "simulated"] = "real"
    pr_closed: bool = False
    message: str


class DemoWorkspaceResponse(BaseModel):
    workspace_id: UUID
    project_id: UUID
    is_demo: bool = True
    redirect_to: str


class DemoSimulationRequest(_StrictModel):
    scenario: Literal["promo", "fx", "inventory"] = "promo"
    project_id: UUID | None = None
    service_name: str | None = Field(default=None, min_length=1, max_length=128)
    environment: str = Field(default="production", min_length=1, max_length=32)
    repo_url: str | None = None
    auto_start: bool = True


class DemoSimulationResponse(BaseModel):
    incident_id: str
    fingerprint: str
    ingest_status: Literal["accepted", "duplicate"]
    occurrence_count: int
    run_id: str | None = None
    status: Literal["queued", "ingested"]
    message: str
