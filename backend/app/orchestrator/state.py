"""Typed state contract shared by every LangGraph node."""

from __future__ import annotations

import operator
from datetime import UTC, datetime
from typing import Annotated, Any, Literal, TypedDict
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field

from app.ingestion.scrubber import scrub_text, scrub_value

AgentStatus = Literal[
    "triaging",
    "reproducing",
    "patching",
    "verifying",
    "awaiting_approval",
    "resolved",
    "escalated",
]

TraceEventType = Literal[
    "node_start",
    "node_end",
    "tool_call",
    "tool_result",
    "retry",
    "sandbox_output",
    "status",
    "error",
]


class TraceEvent(BaseModel):
    """Scrubbed, JSON-safe event emitted on every agent transition/tool call."""

    model_config = ConfigDict(frozen=True)

    event_id: str = Field(default_factory=lambda: uuid4().hex)
    incident_id: str = ""
    run_id: str = ""
    node: str
    event_type: TraceEventType
    message: str
    timestamp: datetime = Field(default_factory=lambda: datetime.now(UTC))
    attempt: int = 0
    duration_ms: int | None = None
    data: dict[str, Any] = Field(default_factory=dict)


class IncidentState(TypedDict, total=False):
    """LangGraph state. Nodes return only the fields they change.

    ``trace_events`` uses an additive reducer so independent node updates are
    merged instead of replacing the accumulated audit trail.
    """

    incident_id: str
    run_id: str
    fingerprint: str
    repo_url: str
    base_commit: str
    trace_id: str | None
    exception_type: str
    error_summary: str
    suspected_files: list[str]
    root_cause_hypothesis: dict[str, Any]
    repro_script_path: str | None
    repro_isolated: bool
    repro_code: str | None
    repro_expected_failure: str
    repro_verified: bool
    sentry_snapshot: dict[str, Any]
    patch_diff: str | None
    attempt_count: int
    max_attempts: int
    last_stderr: str
    last_error_hash: str
    last_failed_tests: list[str]
    baseline_captured: bool
    baseline_exit_code: int | None
    baseline_failed_tests: list[str]
    baseline_output_hash: str
    baseline_stdout: str
    baseline_stderr: str
    baseline_suite: dict[str, Any]
    baseline_key: str
    suite_diff: dict[str, Any]
    verification_verified: bool
    test_passed: bool
    confidence_score: float
    confidence_components: dict[str, float]
    test_diff: str | None
    rejected_test_diff: str
    pr_url: str | None
    pr_mode: Literal["real", "simulated"]
    pr_title: str
    pr_body: str
    is_draft: bool
    resume_from: str
    status: AgentStatus
    trace_events: Annotated[list[TraceEvent], operator.add]

    # Internal fields used by tools; never contain credentials.
    stack_trace: str
    top_frames: list[dict[str, Any]]
    repo_path: str
    branch_name: str
    files_changed: list[str]
    patch_summary: str
    verification_summary: str
    failure_reason: str
    repro_stdout: str
    repro_stderr: str
    verification_stdout: str
    verification_stderr: str


def make_event(
    *,
    incident_id: str,
    node: str,
    event_type: TraceEventType,
    message: str,
    run_id: str = "",
    attempt: int = 0,
    duration_ms: int | None = None,
    data: dict[str, Any] | None = None,
) -> TraceEvent:
    """Build a scrubbed event; callers must not pass credentials in ``data``."""
    cleaned = scrub_value(data or {})
    return TraceEvent(
        incident_id=incident_id,
        run_id=run_id,
        node=node,
        event_type=event_type,
        message=scrub_text(message)[:4000],
        attempt=attempt,
        duration_ms=duration_ms,
        data=cleaned if isinstance(cleaned, dict) else {},
    )


def event_list(event: TraceEvent) -> list[TraceEvent]:
    """Return a reducer-friendly list for one node update."""
    return [event]
