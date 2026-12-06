from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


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
