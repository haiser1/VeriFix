"""Triage agent: bounded repository and observability evidence -> hypothesis."""

from __future__ import annotations

import json
import logging
import time
from typing import Any

from app.agents.common import (
    AgentError,
    AgentServices,
    elapsed_ms,
    safe_relative_file,
)
from app.agents.models import RootCauseHypothesis
from app.agents.prompts import TRIAGE_SYSTEM, runtime_profile_prompt, triage_prompt
from app.agents.test_results import extract_failed_tests
from app.core.logging_config import safe_error
from app.ingestion.scrubber import scrub_text
from app.orchestrator.state import IncidentState, TraceEvent
from app.sandbox.project_detector import detect_project_runtime
from app.tools.code_tools import CodeToolError, CodeTools
from app.tools.observability import ObservabilityError, ObservabilityTools

logger = logging.getLogger(__name__)


class TriageAgent:
    def __init__(self, services: AgentServices) -> None:
        self._services = services

    async def __call__(self, state: IncidentState) -> dict[str, Any]:
        services = self._services
        incident_id = str(state.get("incident_id", ""))
        started = time.monotonic()
        events: list[TraceEvent] = [
            await services.emit(
                state,
                node="triage",
                event_type="node_start",
                message="Triage started",
            )
        ]

        repo = state.get("repo_path", "")
        if not repo:
            raise AgentError("Triage requires a hydrated repository path")
        runtime_profile = detect_project_runtime(repo, services.config.test_command_override)
        code = CodeTools(repo, services.settings)
        frames = state.get("top_frames") or []
        code_evidence = code.evidence_for_frames(frames)
        files = [
            item
            for item in (
                safe_relative_file(repo, str(frame.get("filename", ""))) for frame in frames
            )
            if item
        ][:5]
        related: list[str] = []
        for frame_path in reversed(files):
            for dependency in code.related_files(frame_path):
                if dependency in files or dependency in related:
                    continue
                try:
                    code_evidence += (
                        f"\n\n### {dependency}\n{code.read_code_slice(dependency, 1, 240)}"
                    )
                except CodeToolError:
                    continue
                related.append(dependency)
                if len(related) >= 4:
                    break
            if len(related) >= 4:
                break
        events.append(
            await services.emit(
                state,
                node="triage",
                event_type="tool_result",
                message="Loaded bounded repository evidence",
                data={"files": files + related},
            )
        )

        for frame in frames:
            path = safe_relative_file(repo, str(frame.get("filename", "")))
            if path is None:
                continue
            try:
                lineno = int(frame.get("lineno") or 1)
            except (TypeError, ValueError):
                lineno = 1
            try:
                blame = await code.git_blame(path, max(1, lineno - 2), lineno + 2)
            except CodeToolError:
                continue
            code_evidence = f"{code_evidence}\n\n### git blame: {path}\n{blame}"
            events.append(
                await services.emit(
                    state,
                    node="triage",
                    event_type="tool_result",
                    message="Loaded bounded git blame evidence",
                    data={"file": path},
                )
            )
            break

        symbol = next(
            (
                str(frame.get("function")).strip()
                for frame in frames
                if frame.get("function")
                and str(frame.get("function")).strip() not in {"", "<module>"}
            ),
            "",
        )
        if symbol:
            try:
                refs = code.search_symbol_refs(symbol)
            except CodeToolError:
                refs = ""
            if refs:
                code_evidence = f"{code_evidence}\n\n### symbol references: {symbol}\n{refs}"
            events.append(
                await services.emit(
                    state,
                    node="triage",
                    event_type="tool_result",
                    message="Searched bounded symbol references",
                    data={"symbol": symbol},
                )
            )

        obs = ObservabilityTools(
            services.settings,
            services.config,
            incident_payload={
                "error_summary": state.get("error_summary", ""),
                "top_frames": frames,
            },
            token_provider=services.observability_token_provider,
        )
        observability_evidence = "No observability backend configured."
        snapshot = state.get("sentry_snapshot") or {}
        try:
            trace_id = state.get("trace_id")
            spans = await obs.fetch_otel_spans(trace_id)
            logs = await obs.fetch_surrounding_logs(trace_id)
            observability_evidence = f"Spans: {spans[:20]}\n\nLogs:\n{logs}"
            events.append(
                await services.emit(
                    state,
                    node="triage",
                    event_type="tool_result",
                    message="Fetched bounded observability evidence",
                    data={"span_count": len(spans)},
                )
            )
        except ObservabilityError as exc:
            events.append(
                await services.emit(
                    state,
                    node="triage",
                    event_type="error",
                    message=f"Observability enrichment unavailable: {exc}",
                )
            )
        finally:
            await obs.aclose()

        if snapshot:
            enriched = await _enrich_sentry_snapshot(services, snapshot)
            observability_evidence += "\n\nSentry event:\n" + _snapshot_text(enriched)
            events.append(
                await services.emit(
                    state,
                    node="triage",
                    event_type="tool_result",
                    message="Enriched the Sentry event snapshot",
                    data={
                        "issue_id": str(enriched.get("issue_id") or ""),
                        "event_id": str(enriched.get("event_id") or ""),
                        "frames": len(enriched.get("frames") or []),
                    },
                )
            )

        try:
            hypothesis = await services.llm.complete_json(
                system_prompt=TRIAGE_SYSTEM,
                user_prompt=triage_prompt(
                    incident_id=incident_id,
                    error_summary=state.get("error_summary", ""),
                    stack_trace=state.get("stack_trace", ""),
                    code_evidence=code_evidence,
                    observability_evidence=observability_evidence,
                    runtime_profile=runtime_profile_prompt(runtime_profile),
                ),
                response_model=RootCauseHypothesis,
            )
        except Exception as exc:
            events.append(
                await services.emit(
                    state,
                    node="triage",
                    event_type="error",
                    message=f"Triage LLM failed: {exc}",
                    duration_ms=elapsed_ms(started),
                )
            )
            raise AgentError("Triage LLM failed") from exc

        suspected = [
            path
            for path in hypothesis.suspected_files
            if safe_relative_file(repo, path) is not None
        ]
        if not suspected:
            suspected = list(
                dict.fromkeys(
                    item
                    for item in (
                        safe_relative_file(repo, str(frame.get("filename", ""))) for frame in frames
                    )
                    if item
                )
            )[:5]

        events.append(
            await services.emit(
                state,
                node="triage",
                event_type="node_end",
                message=f"Root cause identified with confidence {hypothesis.confidence:.2f}",
                duration_ms=elapsed_ms(started),
                data={
                    "summary": hypothesis.summary,
                    "root_cause": hypothesis.root_cause,
                    "fix_strategy": hypothesis.fix_strategy,
                    "suspected_files": suspected,
                    "confidence": hypothesis.confidence,
                },
            )
        )
        return {
            "root_cause_hypothesis": hypothesis.model_dump(),
            "suspected_files": suspected,
            "status": "triaging",
            "trace_events": events,
        }


async def _enrich_sentry_snapshot(
    services: AgentServices,
    snapshot: dict[str, Any],
) -> dict[str, Any]:
    """Fill the gaps in a Sentry snapshot; failures keep the baseline."""
    obs = ObservabilityTools(
        services.settings,
        services.config,
        token_provider=services.observability_token_provider,
    )
    try:
        return await obs.fetch_sentry_event(snapshot)
    except Exception as exc:  # noqa: BLE001 - enrichment is best effort
        logger.warning("sentry.enrichment_failed", extra={"error": safe_error(exc)})
        return dict(snapshot)
    finally:
        await obs.aclose()


def _snapshot_text(snapshot: dict[str, Any]) -> str:
    """Bounded text form of a Sentry snapshot for the LLM prompt."""
    frames = snapshot.get("frames") or []
    lines = [
        f"Issue: {snapshot.get('issue_id') or 'unknown'}",
        f"Event: {snapshot.get('event_id') or 'latest'}",
        f"Title: {snapshot.get('title') or ''}",
        f"Culprit: {snapshot.get('culprit') or ''}",
        f"Release: {snapshot.get('release') or ''}",
    ]
    for frame in frames[:20]:
        if not isinstance(frame, dict):
            continue
        lines.append(
            f"- {frame.get('filename')}:{frame.get('lineno')} in {frame.get('function')}"
            f" {frame.get('context_line') or ''}".rstrip()
        )
    tags = snapshot.get("tags") or {}
    if isinstance(tags, dict):
        lines.append(f"Tags: {json.dumps(tags, sort_keys=True, default=str)[:2000]}")
    return scrub_text("\n".join(lines))[:8000]


def failing_test_files(state: IncidentState) -> list[str]:
    """Test files named by the verifier's last failure, for test_diff repairs."""
    paths: list[str] = []
    test_ids = extract_failed_tests(str(state.get("last_stderr") or ""))
    if not test_ids:
        test_ids = list(state.get("last_failed_tests") or [])
    for test_id in test_ids:
        path = test_id.split("::", 1)[0].strip()
        if not path or path in paths:
            continue
        if not path.endswith((".py", ".js", ".jsx", ".ts", ".tsx", ".go", ".rs")):
            continue
        paths.append(path)
        if len(paths) >= 2:
            break
    return paths


def code_evidence_for_state(services: AgentServices, state: IncidentState) -> str:
    """Reusable bounded code evidence for patcher/reproducer prompts."""
    repo = state.get("repo_path", "")
    if not repo:
        return "No repository available."
    tools = CodeTools(repo, services.settings)
    chunks: list[str] = []
    suspected = list(state.get("suspected_files") or [])
    for path in suspected:
        try:
            chunks.append(f"### {path}\n{tools.read_code_slice(path, 1, 240)}")
        except CodeToolError:
            continue
    for path in failing_test_files(state):
        if path in suspected:
            continue
        try:
            chunks.append(f"### {path} (failing test)\n{tools.read_code_slice(path, 1, 240)}")
        except CodeToolError:
            continue
    related: list[str] = []
    for path in reversed(suspected):
        for dependency in tools.related_files(path):
            if dependency in suspected or dependency in related:
                continue
            try:
                chunks.append(f"### {dependency}\n{tools.read_code_slice(dependency, 1, 240)}")
            except CodeToolError:
                continue
            related.append(dependency)
            if len(related) >= 4:
                break
        if len(related) >= 4:
            break
    if not chunks:
        chunks.append(tools.evidence_for_frames(state.get("top_frames") or []))
    return "\n\n".join(chunks)
