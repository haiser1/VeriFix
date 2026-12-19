"""Triage agent: bounded repository and observability evidence -> hypothesis."""

from __future__ import annotations

import json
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
from app.ingestion.scrubber import scrub_text
from app.orchestrator.state import IncidentState, TraceEvent
from app.sandbox.project_detector import detect_project_runtime
from app.tools.code_tools import CodeToolError, CodeTools
from app.tools.observability import ObservabilityError, ObservabilityTools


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
        frames = state.get("top_frames") or []
        stack_trace = str(state.get("stack_trace") or "")
        error_summary = str(state.get("error_summary") or "")
        exception_type = str(state.get("exception_type") or "")
        trace_id = state.get("trace_id")
        raw_snapshot = state.get("sentry_snapshot")
        sentry_snapshot: dict[str, Any] = raw_snapshot if isinstance(raw_snapshot, dict) else {}
        enriched_snapshot = sentry_snapshot
        obs = ObservabilityTools(
            services.settings,
            services.config,
            incident_payload={
                "error_summary": error_summary,
                "top_frames": frames,
            },
            sentry_snapshot=sentry_snapshot or None,
        )
        try:
            if sentry_snapshot:
                enriched_snapshot = await obs.enrich_sentry_context(sentry_snapshot)
                enriched_frames = enriched_snapshot.get("frames")
                if isinstance(enriched_frames, list):
                    frame_dicts = [item for item in enriched_frames if isinstance(item, dict)]
                    if frame_dicts:
                        frames = frame_dicts
                if enriched_snapshot.get("stack_trace"):
                    stack_trace = str(enriched_snapshot["stack_trace"])
                if enriched_snapshot.get("error_summary"):
                    error_summary = str(enriched_snapshot["error_summary"])
                if enriched_snapshot.get("exception_type"):
                    exception_type = str(enriched_snapshot["exception_type"])
                if not trace_id and enriched_snapshot.get("trace_id"):
                    trace_id = str(enriched_snapshot["trace_id"])
                events.append(
                    await services.emit(
                        state,
                        node="triage",
                        event_type="tool_result",
                        message="Processed Sentry incident context",
                        data={
                            "enriched": bool(enriched_snapshot.get("enriched")),
                            "frame_count": len(frames),
                        },
                    )
                )

            code = CodeTools(repo, services.settings)
            code_evidence = code.evidence_for_frames(frames)
            files = [
                item
                for item in (
                    safe_relative_file(repo, str(frame.get("filename", "")))
                    for frame in frames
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

            sentry_evidence = ""
            if sentry_snapshot:
                compact_snapshot = {
                    key: enriched_snapshot.get(key)
                    for key in (
                        "resource",
                        "org_slug",
                        "issue_id",
                        "event_id",
                        "title",
                        "culprit",
                        "release",
                        "tags",
                        "request",
                        "breadcrumbs",
                        "frames",
                        "stack_trace",
                        "exception_type",
                        "error_summary",
                        "trace_id",
                        "enriched",
                    )
                    if enriched_snapshot.get(key) is not None
                }
                sentry_evidence = scrub_text(
                    json.dumps(compact_snapshot, sort_keys=True, default=str)
                )[: services.settings.agent_max_tool_chars]
            observability_evidence = (
                f"Sentry context:\n{sentry_evidence}"
                if sentry_evidence
                else "No observability backend configured."
            )
            try:
                spans = await obs.fetch_otel_spans(trace_id)
                logs = await obs.fetch_surrounding_logs(trace_id)
                span_evidence = f"Spans: {spans[:20]}\n\nLogs:\n{logs}"
                observability_evidence = (
                    f"Sentry context:\n{sentry_evidence}\n\n{span_evidence}"
                    if sentry_evidence
                    else span_evidence
                )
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

        try:
            hypothesis = await services.llm.complete_json(
                system_prompt=TRIAGE_SYSTEM,
                user_prompt=triage_prompt(
                    incident_id=incident_id,
                    error_summary=error_summary,
                    stack_trace=stack_trace,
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
        update: dict[str, Any] = {
            "root_cause_hypothesis": hypothesis.model_dump(),
            "suspected_files": suspected,
            "status": "triaging",
            "trace_events": events,
        }
        if sentry_snapshot:
            update.update(
                {
                    "sentry_snapshot": enriched_snapshot,
                    "top_frames": frames,
                    "stack_trace": stack_trace,
                    "error_summary": error_summary,
                    "exception_type": exception_type,
                    "trace_id": trace_id,
                }
            )
        return update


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
