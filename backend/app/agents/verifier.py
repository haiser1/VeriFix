"""Verifier agent: deterministic test execution, stagnation detection, scoring."""

from __future__ import annotations

import asyncio
import time
from typing import Any

from app.agents.common import AgentServices, elapsed_ms
from app.agents.test_results import extract_failed_tests, normalized_output_hash
from app.ingestion.scrubber import scrub_text
from app.orchestrator.state import IncidentState, TraceEvent
from app.sandbox.diff_guard import touches_sensitive_files
from app.sandbox.project_detector import detect_project_runtime


class VerifierAgent:
    def __init__(self, services: AgentServices) -> None:
        self._services = services

    async def __call__(self, state: IncidentState) -> dict[str, Any]:
        services = self._services
        incident_id = str(state.get("incident_id", ""))
        attempt = int(state.get("attempt_count", 0))
        max_attempts = int(state.get("max_attempts", 3))
        started = time.monotonic()
        events: list[TraceEvent] = [
            await services.emit(
                state,
                node="verifier",
                event_type="node_start",
                message="Verification started",
                attempt=attempt,
            )
        ]

        if not state.get("patch_diff"):
            failure = state.get("last_stderr") or "No patch was available to verify"
            events.append(
                await services.emit(
                    state,
                    node="verifier",
                    event_type="error",
                    message="Skipped sandbox execution because no patch was applied",
                    attempt=attempt,
                )
            )
            return await _failure_update(
                services=services,
                state=state,
                attempt=attempt,
                max_attempts=max_attempts,
                failure=failure,
                stdout="",
                stderr="",
                events=events,
            )

        repo = state.get("repo_path", "")
        profile = detect_project_runtime(
            repo, services.config.test_command_override
        )
        if profile.include_node_modules:
            result = await asyncio.to_thread(
                services.sandbox.run,
                str(repo),
                profile.verify_command,
                28,
                {"incident": incident_id, "phase": "verifier"},
                True,
            )
        else:
            result = await asyncio.to_thread(
                services.sandbox.run,
                str(repo),
                profile.verify_command,
                28,
                {"incident": incident_id, "phase": "verifier"},
            )
        combined = f"{result.stdout}\n{result.stderr}"
        current_failed = extract_failed_tests(combined)
        baseline_failed = {
            item
            for item in (state.get("baseline_failed_tests") or [])
            if not _same_test(item, state.get("repro_script_path"))
        }
        repro_failed = any(
            _same_test(item, state.get("repro_script_path"))
            for item in current_failed
        )
        new_failures = [
            item for item in current_failed if item not in baseline_failed
        ]
        baseline_captured = bool(state.get("baseline_captured"))
        unchanged_baseline = (
            baseline_captured
            and str(state.get("baseline_output_hash", ""))
            == normalized_output_hash(combined)
        )
        test_passed = (
            not result.timed_out
            and result.exit_code == 0
            or (
                not result.timed_out
                and baseline_captured
                and not repro_failed
                and not new_failures
                and (bool(current_failed) or unchanged_baseline)
            )
        )
        events.append(
            await services.emit(
                state,
                node="verifier",
                event_type="sandbox_output",
                message=(
                    "Sandbox test suite passed"
                    if test_passed
                    else "Sandbox test suite failed"
                ),
                attempt=attempt,
                duration_ms=elapsed_ms(started),
                data={
                    "exit_code": result.exit_code,
                    "timed_out": result.timed_out,
                    "failed_tests": current_failed[:50],
                    "baseline_failed_tests": sorted(baseline_failed)[:50],
                    "new_failures": new_failures[:50],
                    "stdout": result.stdout[:2000],
                    "stderr": result.stderr[:2000],
                },
            )
        )

        if test_passed:
            confidence, components = _confidence(state)
            summary = (
                "All sandbox tests passed after the patch."
                if result.exit_code == 0
                else (
                    "The reproduction passes and no new test failures were "
                    "introduced; pre-existing failures remain unchanged."
                )
            )
            events.append(
                await services.emit(
                    state,
                    node="verifier",
                    event_type="node_end",
                    message=f"Verification passed with confidence {confidence:.2f}",
                    attempt=attempt,
                    duration_ms=elapsed_ms(started),
                    data={"confidence": confidence, "components": components},
                )
            )
            return {
                "test_passed": True,
                "confidence_score": confidence,
                "confidence_components": components,
                "verification_summary": summary,
                "verification_stdout": result.stdout[
                    : services.settings.agent_max_tool_chars
                ],
                "verification_stderr": result.stderr[
                    : services.settings.agent_max_tool_chars
                ],
                "last_stderr": "",
                "failure_reason": "",
                "status": "verifying",
                "trace_events": events,
            }

        failure = _verification_failure(
            combined,
            current_failed=current_failed,
            baseline_failed=baseline_failed,
            new_failures=new_failures,
            repro_failed=repro_failed,
            repro_path=state.get("repro_script_path"),
        )
        return await _failure_update(
            services=services,
            state=state,
            attempt=attempt,
            max_attempts=max_attempts,
            failure=failure,
            stdout=result.stdout,
            stderr=result.stderr,
            events=events,
        )


async def _failure_update(
    *,
    services: AgentServices,
    state: IncidentState,
    attempt: int,
    max_attempts: int,
    failure: str,
    stdout: str,
    stderr: str,
    events: list[TraceEvent],
) -> dict[str, Any]:
    if not failure.strip():
        failure = "Verification failed without output"
    cleaned = scrub_text(failure)[:12000]
    error_hash = _error_hash(cleaned)
    previous_hash = str(state.get("last_error_hash", ""))
    stagnated = bool(previous_hash) and previous_hash == error_hash
    exhausted = attempt >= max_attempts
    escalated = stagnated or exhausted
    reason = (
        "Identical failure repeated; stopping to avoid a patch loop"
        if stagnated
        else f"Maximum patch attempts reached ({max_attempts})"
        if exhausted
        else "Tests failed; retrying with the verifier output"
    )
    events.append(
        await services.emit(
            state,
            node="verifier",
            event_type="error" if escalated else "retry",
            message=reason,
            attempt=attempt,
            data={"stagnated": stagnated, "exhausted": exhausted},
        )
    )
    return {
        "test_passed": False,
        "last_stderr": cleaned,
        "last_error_hash": error_hash,
        "verification_stdout": stdout[:12000],
        "verification_stderr": stderr[:12000],
        "verification_summary": reason,
        "failure_reason": reason,
        "confidence_score": 0.0,
        "status": "escalated" if escalated else "patching",
        "trace_events": events,
    }


def _verification_failure(
    output: str,
    *,
    current_failed: list[str],
    baseline_failed: set[str],
    new_failures: list[str],
    repro_failed: bool,
    repro_path: Any,
) -> str:
    if repro_failed:
        return (
            f"Reproduction test still fails after the patch: "
            f"{repro_path or 'unknown path'}\n{output}"
        )
    if new_failures:
        return "New test failures introduced: " + ", ".join(new_failures[:20]) + (
            f"\n{output}"
        )
    if current_failed:
        unchanged = [item for item in current_failed if item in baseline_failed]
        if unchanged and len(unchanged) == len(current_failed):
            return "Pre-existing baseline failures changed output:\n" + output
    return output


def _same_test(value: str, repro_path: Any) -> bool:
    if not repro_path:
        return False
    path = str(repro_path).rstrip("/")
    return value == path or value.startswith(f"{path}::") or value.startswith(f"{path}/")


def _error_hash(output: str) -> str:
    return normalized_output_hash(output)


def _confidence(state: IncidentState) -> tuple[float, dict[str, float]]:
    components = {
        "base": 0.80,
        "repro_verified": 0.20 if state.get("repro_verified") else 0.0,
        "attempt_penalty": -0.05 * max(0, int(state.get("attempt_count", 1)) - 1),
        "sensitive_files": (
            -0.10
            if touches_sensitive_files(state.get("files_changed") or [])
            else 0.0
        ),
    }
    score = sum(components.values())
    return round(max(0.0, min(score, 1.0)), 2), {
        key: round(value, 2) for key, value in components.items()
    }
