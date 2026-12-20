"""Verifier agent: deterministic test execution, stagnation detection, scoring."""

from __future__ import annotations

import time
from typing import Any

from app.agents.common import AgentServices, elapsed_ms
from app.agents.test_outcomes import (
    SuiteDiff,
    SuiteReport,
    compare_suite,
    run_suite,
)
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
                    message="Verification skipped: no patch was applied (defensive guard)",
                    attempt=attempt,
                    duration_ms=elapsed_ms(started),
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
                failed_tests=extract_failed_tests(failure),
                events=events,
                duration_ms=elapsed_ms(started),
            )

        repo = state.get("repo_path", "")
        profile = detect_project_runtime(repo, services.config.test_command_override)
        repro_path = state.get("repro_script_path")
        isolated_repro = bool(state.get("repro_isolated")) and bool(repro_path)

        # The isolated reproduction test is gated on its own: pytest's default
        # `norecursedirs` keeps `.verifix/` out of the repo's full suite.
        if isolated_repro:
            repro_result = await services.sandbox.run(
                str(repo),
                profile.repro_command(str(repro_path)),
                28,
                {"incident": incident_id, "phase": "verify-repro"},
                profile.include_node_modules,
            )
            repro_ok = not repro_result.timed_out and repro_result.exit_code == 0
            events.append(
                await services.emit(
                    state,
                    node="verifier",
                    event_type="sandbox_output",
                    message=(
                        "Reproduction test passes after the patch"
                        if repro_ok
                        else "Reproduction test still fails after the patch"
                    ),
                    attempt=attempt,
                    duration_ms=elapsed_ms(started),
                    data={
                        "phase": "repro",
                        "exit_code": repro_result.exit_code,
                        "timed_out": repro_result.timed_out,
                        "stderr": repro_result.stderr[:2000],
                    },
                )
            )
            if not repro_ok:
                combined = f"{repro_result.stdout}\n{repro_result.stderr}"
                return await _failure_update(
                    services=services,
                    state=state,
                    attempt=attempt,
                    max_attempts=max_attempts,
                    failure=(
                        f"Reproduction test still fails after the patch: {repro_path}\n{combined}"
                    ),
                    stdout=repro_result.stdout,
                    stderr=repro_result.stderr,
                    failed_tests=extract_failed_tests(combined),
                    events=events,
                    duration_ms=elapsed_ms(started),
                )

        result, patched_suite = await run_suite(
            services.sandbox,
            workspace=str(repo),
            command=services.effective_verify_command(profile.verify_command),
            run_id=str(state.get("run_id", "")) or incident_id,
            phase="verifier",
            labels={"incident": incident_id, "phase": "verifier"},
            include_node_modules=profile.include_node_modules,
        )
        combined = f"{result.stdout}\n{result.stderr}"
        current_failed = extract_failed_tests(combined)
        baseline_suite = SuiteReport.from_state(state.get("baseline_suite"))
        diff = compare_suite(baseline_suite, patched_suite)
        baseline_failed = {
            item
            for item in (state.get("baseline_failed_tests") or [])
            if not _same_test(item, repro_path)
        }
        repro_failed = any(_same_test(item, repro_path) for item in current_failed)
        new_failures = [item for item in current_failed if item not in baseline_failed]
        baseline_captured = bool(state.get("baseline_captured"))
        unchanged_baseline = baseline_captured and str(
            state.get("baseline_output_hash", "")
        ) == normalized_output_hash(combined)
        # Differential comparison needs both reports; anything else falls back
        # to the exit-code and failing-test-name comparison used before it.
        differential = diff.differential_supported and diff.baseline_available
        if differential and patched_suite.available:
            test_passed, verified = _differential_verdict(diff, result)
        else:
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
            verified = test_passed and not diff.unverified_due_to_sandbox
        events.append(
            await services.emit(
                state,
                node="verifier",
                event_type="sandbox_output",
                message=(
                    "Sandbox test suite passed" if test_passed else "Sandbox test suite failed"
                ),
                attempt=attempt,
                duration_ms=elapsed_ms(started),
                data={
                    "exit_code": result.exit_code,
                    "timed_out": result.timed_out,
                    "failed_tests": current_failed[:50],
                    "baseline_failed_tests": sorted(baseline_failed)[:50],
                    "new_failures": new_failures[:50],
                    "suite_diff": diff.to_state(),
                    "verified": verified,
                    "stdout": result.stdout[:2000],
                    "stderr": result.stderr[:2000],
                },
            )
        )

        if test_passed:
            confidence, components = _confidence(state)
            summary = _verification_summary(diff, verified, result, differential)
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
                "verification_verified": verified,
                "suite_diff": diff.to_state(),
                "confidence_score": confidence,
                "confidence_components": components,
                "verification_summary": summary,
                "verification_stdout": result.stdout[: services.settings.agent_max_tool_chars],
                "verification_stderr": result.stderr[: services.settings.agent_max_tool_chars],
                "last_stderr": "",
                "last_failed_tests": [],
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
            repro_path=repro_path,
            diff=diff,
        )
        return await _failure_update(
            services=services,
            state=state,
            attempt=attempt,
            max_attempts=max_attempts,
            failure=failure,
            stdout=result.stdout,
            stderr=result.stderr,
            failed_tests=current_failed,
            events=events,
            duration_ms=elapsed_ms(started),
            suite_diff=diff,
        )


def _differential_verdict(diff: SuiteDiff, result: Any) -> tuple[bool, bool]:
    """Return (patch allowed to proceed, suite fully verified)."""
    if diff.blocking:
        return False, False
    if result.timed_out:
        return False, False
    if result.exit_code == 0:
        return True, True
    # Failures exist that the baseline already had: allowed, but the suite is
    # not verified, so the summary must say so instead of claiming green.
    return True, False


def _verification_summary(diff: SuiteDiff, verified: bool, result: Any, differential: bool) -> str:
    if result.exit_code == 0:
        summary = "All sandbox tests passed after the patch."
        if verified:
            return summary
        reasons = ", ".join(diff.unverified_due_to_sandbox) or "baseline comparison incomplete"
        return f"{summary} Unverified against a baseline: {reasons}."
    if not differential:
        return (
            "The reproduction passes and no new test failures were "
            "introduced; pre-existing failures remain unchanged."
        )
    parts = ["The reproduction test passes after the patch."]
    if diff.pre_existing_failures or diff.pre_existing_env_errors:
        parts.append(
            f"{len(diff.pre_existing_failures)} pre-existing test failure(s) and "
            f"{len(diff.pre_existing_env_errors)} pre-existing environment error(s) "
            "remain unchanged from the baseline; the suite is not fully verified."
        )
    else:
        parts.append("No new test failures were introduced by the patch.")
    if diff.fixed_existing_tests:
        parts.append(f"{len(diff.fixed_existing_tests)} previously failing test(s) now pass.")
    if not verified:
        reasons = ", ".join(diff.unverified_due_to_sandbox) or "baseline comparison incomplete"
        parts.append(f"Unverified due to sandbox limits: {reasons}.")
    return " ".join(parts)


async def _failure_update(
    *,
    services: AgentServices,
    state: IncidentState,
    attempt: int,
    max_attempts: int,
    failure: str,
    stdout: str,
    stderr: str,
    failed_tests: list[str],
    events: list[TraceEvent],
    duration_ms: int | None = None,
    suite_diff: SuiteDiff | None = None,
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
            duration_ms=duration_ms,
            data={"stagnated": stagnated, "exhausted": exhausted},
        )
    )
    return {
        "test_passed": False,
        "last_stderr": cleaned,
        "last_error_hash": error_hash,
        "last_failed_tests": failed_tests[:50],
        "suite_diff": suite_diff.to_state() if suite_diff is not None else {},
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
    diff: SuiteDiff | None = None,
) -> str:
    if repro_failed:
        return (
            f"Reproduction test still fails after the patch: "
            f"{repro_path or 'unknown path'}\n{output}"
        )
    if diff is not None and diff.blocking:
        if diff.new_regressions:
            return (
                "New test failures introduced: "
                + ", ".join(diff.new_regressions[:20])
                + f"\n{output}"
            )
        return "; ".join(diff.blocking_reasons) + f"\n{output}"
    if new_failures:
        return "New test failures introduced: " + ", ".join(new_failures[:20]) + (f"\n{output}")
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
            -0.10 if touches_sensitive_files(state.get("files_changed") or []) else 0.0
        ),
    }
    score = sum(components.values())
    return round(max(0.0, min(score, 1.0)), 2), {
        key: round(value, 2) for key, value in components.items()
    }
