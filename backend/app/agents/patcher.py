"""Patch Architect agent: validate and apply a bounded unified diff."""

from __future__ import annotations

import difflib
import time
from pathlib import Path
from typing import Any

from app.agents.common import AgentError, AgentServices, elapsed_ms
from app.agents.models import PatchPlan, RegressionTestPlan
from app.agents.prompts import (
    PATCHER_SYSTEM,
    TEST_REPAIR_SYSTEM,
    patcher_prompt,
    runtime_profile_prompt,
    test_repair_prompt,
)
from app.agents.test_results import extract_failed_tests, normalized_output_hash
from app.agents.triage import code_evidence_for_state, failing_test_files
from app.orchestrator.state import IncidentState, TraceEvent
from app.sandbox.diff_guard import DiffGuard, DiffGuardError
from app.sandbox.project_detector import ProjectRuntimeProfile, detect_project_runtime
from app.sandbox.runner import SandboxResult
from app.sandbox.search_replace import SearchReplaceError, search_replace_to_diff


class PatcherAgent:
    def __init__(self, services: AgentServices) -> None:
        self._services = services

    async def __call__(self, state: IncidentState) -> dict[str, Any]:
        services = self._services
        started = time.monotonic()
        attempt = int(state.get("attempt_count", 0)) + 1
        max_attempts = int(state.get("max_attempts", 3))
        events: list[TraceEvent] = [
            await services.emit(
                state,
                node="patcher",
                event_type="node_start" if attempt == 1 else "retry",
                message=f"Patch attempt {attempt} started",
                attempt=attempt,
            )
        ]
        if attempt > max_attempts:
            events.append(
                await services.emit(
                    state,
                    node="patcher",
                    event_type="error",
                    message="Maximum patch attempts reached",
                    attempt=attempt,
                    duration_ms=elapsed_ms(started),
                )
            )
            return {
                "attempt_count": attempt - 1,
                "status": "escalated",
                "failure_reason": "Maximum patch attempts reached",
                "trace_events": events,
            }

        repo = state.get("repo_path", "")
        if not repo:
            raise AgentError("Patcher requires a hydrated repository path")
        repro_path = state.get("repro_script_path")
        keep_paths = [repro_path] if repro_path else []
        guard = DiffGuard(services.settings, protected_paths=keep_paths)
        await services.git.reset_tracked(repo, keep_paths=keep_paths)
        runtime_profile = detect_project_runtime(repo, services.config.test_command_override)

        baseline_update: dict[str, Any] = {}
        if not state.get("baseline_captured"):
            baseline_update = await _capture_baseline(
                services=services,
                state=state,
                repo=repo,
                profile=runtime_profile,
                events=events,
            )

        preserved_test_diff = state.get("test_diff") or ""
        if not preserved_test_diff.strip():
            preserved_test_diff = ""
        rejected_test_diff = state.get("rejected_test_diff") or ""
        hypothesis = state.get("root_cause_hypothesis") or {}
        evidence = code_evidence_for_state(services, state)
        try:
            plan = await services.llm.complete_json(
                system_prompt=PATCHER_SYSTEM,
                user_prompt=patcher_prompt(
                    error_summary=state.get("error_summary", ""),
                    root_cause=str(hypothesis.get("root_cause", "")),
                    fix_strategy=str(hypothesis.get("fix_strategy", "")),
                    repro_path=str(state.get("repro_script_path", "")),
                    repro_code=str(state.get("repro_code", "")),
                    repro_expected_failure=str(state.get("repro_expected_failure", "")),
                    repro_stdout=str(state.get("repro_stdout", "")),
                    repro_stderr=str(state.get("repro_stderr", "")),
                    prior_test_diff=preserved_test_diff,
                    rejected_test_diff=rejected_test_diff,
                    baseline_failures="\n".join(state.get("baseline_failed_tests") or []),
                    code_evidence=evidence,
                    previous_failure=state.get("last_stderr", ""),
                    attempt=attempt,
                    runtime_profile=runtime_profile_prompt(runtime_profile),
                ),
                response_model=PatchPlan,
            )
        except Exception as exc:
            events.append(
                await services.emit(
                    state,
                    node="patcher",
                    event_type="error",
                    message=f"Patcher LLM failed: {exc}",
                    attempt=attempt,
                    duration_ms=elapsed_ms(started),
                )
            )
            raise AgentError("Patcher LLM failed") from exc

        new_test_diff = plan.test_diff or ""
        if not new_test_diff.strip():
            new_test_diff = ""
        app_diff = plan.diff
        if not app_diff.strip() and plan.edits:
            try:
                app_diff = search_replace_to_diff(repo, plan.edits)
            except SearchReplaceError as exc:
                events.append(
                    await services.emit(
                        state,
                        node="patcher",
                        event_type="error",
                        message=f"Search/replace patch rejected: {exc}",
                        attempt=attempt,
                        duration_ms=elapsed_ms(started),
                        data={"edits": [edit.path for edit in plan.edits]},
                    )
                )
                return {
                    **baseline_update,
                    "attempt_count": attempt,
                    "patch_diff": None,
                    "test_diff": preserved_test_diff or None,
                    "rejected_test_diff": "",
                    "patch_summary": plan.summary,
                    "files_changed": [],
                    "last_stderr": str(exc),
                    "failure_reason": f"Search/replace patch rejected: {exc}",
                    "test_passed": False,
                    "status": "patching",
                    "trace_events": events,
                }
        if repro_path and new_test_diff and _diff_touches_path(new_test_diff, str(repro_path)):
            new_test_diff = ""
        failing_tests = [
            path for path in failing_test_files(state) if not repro_path or path != str(repro_path)
        ]
        if attempt > 1 and not new_test_diff and failing_tests:
            events.append(
                await services.emit(
                    state,
                    node="patcher",
                    event_type="tool_call",
                    message="Requested targeted test_diff repair",
                    attempt=attempt,
                    data={"failing_tests": failing_tests},
                )
            )
            try:
                repaired = await services.llm.complete_json(
                    system_prompt=TEST_REPAIR_SYSTEM,
                    user_prompt=test_repair_prompt(
                        failing_tests="\n".join(failing_tests),
                        previous_failure=str(state.get("last_stderr") or ""),
                        code_evidence=evidence,
                        rejected_test_diff=rejected_test_diff,
                    ),
                    response_model=RegressionTestPlan,
                )
            except Exception as exc:
                events.append(
                    await services.emit(
                        state,
                        node="patcher",
                        event_type="error",
                        message=f"Test repair LLM failed: {exc}",
                        attempt=attempt,
                        duration_ms=elapsed_ms(started),
                    )
                )
                raise AgentError("Test repair LLM failed") from exc
            new_test_diff = (
                _diff_from_full_files(repo, repaired.files)
                if repaired.files
                else repaired.test_diff
            )
            events.append(
                await services.emit(
                    state,
                    node="patcher",
                    event_type="tool_result",
                    message="Generated targeted test_diff repair",
                    attempt=attempt,
                    data={"summary": repaired.summary, "test_diff": new_test_diff[:4000]},
                )
            )
        effective_test_diff = new_test_diff or preserved_test_diff
        app_validation = guard.validate(repo, app_diff)
        test_validation = guard.validate(repo, effective_test_diff) if effective_test_diff else None
        reanchored = app_validation.reanchored or (
            test_validation is not None and test_validation.reanchored
        )
        reanchor_details = list(app_validation.reanchor_details) + list(
            test_validation.reanchor_details if test_validation is not None else ()
        )
        validation_error = _validation_error(
            app_validation,
            test_validation,
            max_files=services.settings.diff_max_files,
        )
        if validation_error is not None:
            events.append(
                await services.emit(
                    state,
                    node="patcher",
                    event_type="error",
                    message=f"Patch rejected by DiffGuard: {validation_error}",
                    attempt=attempt,
                    duration_ms=elapsed_ms(started),
                    data={
                        "errors": validation_error.split("; "),
                        "diff": app_diff[:4000],
                        "test_diff": effective_test_diff[:4000],
                    },
                )
            )
            rejected = (
                effective_test_diff
                if test_validation is not None and not test_validation.passed
                else ""
            )
            return {
                **baseline_update,
                "attempt_count": attempt,
                "patch_diff": None,
                "test_diff": effective_test_diff
                if test_validation and test_validation.passed
                else None,
                "rejected_test_diff": rejected,
                "patch_summary": plan.summary,
                "files_changed": [],
                "last_stderr": validation_error,
                "failure_reason": f"Patch rejected by DiffGuard: {validation_error}",
                "test_passed": False,
                "status": "patching",
                "trace_events": events,
            }

        try:
            guard.apply(repo, app_diff)
            if effective_test_diff:
                guard.apply(repo, effective_test_diff)
        except DiffGuardError as exc:
            events.append(
                await services.emit(
                    state,
                    node="patcher",
                    event_type="error",
                    message=f"Patch could not be applied: {exc}",
                    attempt=attempt,
                    duration_ms=elapsed_ms(started),
                )
            )
            return {
                **baseline_update,
                "attempt_count": attempt,
                "patch_diff": None,
                "test_diff": preserved_test_diff or None,
                "rejected_test_diff": effective_test_diff,
                "patch_summary": plan.summary,
                "files_changed": [],
                "last_stderr": str(exc),
                "failure_reason": f"Patch could not be applied: {exc}",
                "test_passed": False,
                "status": "patching",
                "trace_events": events,
            }

        files_changed = _combined_files(app_validation, test_validation)
        applied_app_diff = app_validation.applied_diff or app_diff
        applied_test_diff = (
            (test_validation.applied_diff if test_validation is not None else "")
            or effective_test_diff
        )
        combined_diff = applied_app_diff
        if applied_test_diff:
            combined_diff = f"{combined_diff.rstrip()}\n{applied_test_diff}\n"
        test_files = list(test_validation.files_changed) if test_validation is not None else []
        test_note = ""
        if test_files:
            action = "included" if new_test_diff else "preserved"
            test_note = f"; {action} test changes in {len(test_files)} file(s)"
        events.append(
            await services.emit(
                state,
                node="patcher",
                event_type="tool_result",
                message=f"Patch applied to {len(files_changed)} file(s){test_note}",
                attempt=attempt,
                duration_ms=elapsed_ms(started),
                data={
                    "files_changed": list(files_changed),
                    "test_files": test_files,
                    "test_diff_preserved": bool(effective_test_diff),
                    "patch_diff": combined_diff,
                    "patch_summary": plan.summary,
                    "confidence": plan.confidence,
                    "reanchored": reanchored,
                    "reanchor_details": reanchor_details,
                },
            )
        )
        return {
            **baseline_update,
            "attempt_count": attempt,
            "patch_diff": combined_diff,
            "test_diff": effective_test_diff or None,
            "rejected_test_diff": "",
            "patch_summary": plan.summary,
            "files_changed": list(files_changed),
            "last_stderr": "",
            "test_passed": False,
            "confidence_score": plan.confidence,
            "status": "patching",
            "trace_events": events,
        }


async def _capture_baseline(
    *,
    services: AgentServices,
    state: IncidentState,
    repo: str,
    profile: ProjectRuntimeProfile,
    events: list[TraceEvent],
) -> dict[str, Any]:
    incident_id = str(state.get("incident_id", ""))
    result = await _run_suite(
        services=services,
        repo=repo,
        profile=profile,
        incident_id=incident_id,
        phase="baseline",
    )
    combined = f"{result.stdout}\n{result.stderr}"
    failed_tests = extract_failed_tests(combined)
    events.append(
        await services.emit(
            state,
            node="patcher",
            event_type="sandbox_output",
            message=(
                "Captured pre-patch test baseline"
                if not result.timed_out
                else "Pre-patch test baseline timed out"
            ),
            data={
                "exit_code": result.exit_code,
                "timed_out": result.timed_out,
                "failed_tests": failed_tests[:50],
                "stdout": result.stdout[:2000],
                "stderr": result.stderr[:2000],
            },
        )
    )
    return {
        "baseline_captured": True,
        "baseline_exit_code": result.exit_code,
        "baseline_failed_tests": failed_tests,
        "baseline_output_hash": normalized_output_hash(combined),
        "baseline_stdout": result.stdout[: services.settings.agent_max_tool_chars],
        "baseline_stderr": result.stderr[: services.settings.agent_max_tool_chars],
    }


async def _run_suite(
    *,
    services: AgentServices,
    repo: str,
    profile: ProjectRuntimeProfile,
    incident_id: str,
    phase: str,
) -> SandboxResult:
    return await services.sandbox.run(
        str(repo),
        services.effective_verify_command(profile.verify_command),
        28,
        {"incident": incident_id, "phase": phase},
        profile.include_node_modules,
    )


def _diff_from_full_files(repo: str, files: dict[str, str]) -> str:
    root = Path(repo).resolve()
    chunks: list[str] = []
    for relative_path, content in files.items():
        rel = Path(relative_path)
        if rel.is_absolute() or ".." in rel.parts:
            continue
        target = (root / rel).resolve()
        if not target.is_relative_to(root) or not target.is_file() or target.is_symlink():
            continue
        old = target.read_text(encoding="utf-8", errors="replace")
        if not content.endswith("\n"):
            content += "\n"
        if old == content:
            continue
        diff = difflib.unified_diff(
            old.splitlines(keepends=True),
            content.splitlines(keepends=True),
            fromfile=f"a/{rel.as_posix()}",
            tofile=f"b/{rel.as_posix()}",
        )
        chunks.append("".join(diff))
    return "".join(chunks)


def _validation_error(
    app_validation: Any,
    test_validation: Any,
    *,
    max_files: int,
) -> str | None:
    errors: list[str] = []
    if not app_validation.passed:
        errors.extend(app_validation.errors or ("Patch validation failed",))
    if test_validation is not None and not test_validation.passed:
        errors.extend(test_validation.errors or ("Test patch validation failed",))
    combined = set(app_validation.files_changed)
    if test_validation is not None:
        combined.update(test_validation.files_changed)
    if len(combined) > max_files:
        errors.append(f"Patch changes {len(combined)} files; limit is {max_files}")
    return "; ".join(errors) if errors else None


def _diff_touches_path(patch_diff: str, path: str) -> bool:
    return f"a/{path}" in patch_diff or f"b/{path}" in patch_diff


def _combined_files(app_validation: Any, test_validation: Any) -> list[str]:
    files = list(app_validation.files_changed)
    if test_validation is not None:
        for filename in test_validation.files_changed:
            if filename not in files:
                files.append(filename)
    return files
