"""Reproducer agent: generate and execute a failing pytest regression."""

from __future__ import annotations

import asyncio
import re
import time
from pathlib import Path, PurePosixPath
from typing import Any

from app.agents.common import AgentError, AgentServices, elapsed_ms
from app.agents.models import ReproPlan
from app.agents.prompts import (
    REPRODUCER_SYSTEM,
    reproducer_prompt,
    reproducer_repair_prompt,
    runtime_profile_prompt,
)
from app.agents.triage import code_evidence_for_state
from app.orchestrator.state import IncidentState, TraceEvent
from app.sandbox.dependency_probe import dependency_preflight_command
from app.sandbox.project_detector import ProjectRuntimeProfile, detect_project_runtime
from app.sandbox.runner import SandboxResult

_ALLOWED_TEST_EXTENSIONS = frozenset(
    {
        ".py",
        ".ts",
        ".tsx",
        ".mts",
        ".cts",
        ".js",
        ".jsx",
        ".mjs",
        ".cjs",
        ".go",
        ".rs",
        ".java",
        ".kt",
        ".rb",
        ".php",
        ".cs",
        ".fs",
        ".c",
        ".cc",
        ".cpp",
        ".cxx",
        ".swift",
        ".exs",
        ".dart",
    }
)
_ALLOWED_TEST_DIRS = frozenset(
    {
        "tests",
        "test",
        "__tests__",
        "spec",
        "src/test",
        "src/test/java",
        "src/test/kotlin",
        "Tests",
    }
)
_EXCLUDED_TEST_DIRS = frozenset(
    {".git", ".venv", "venv", "node_modules", "dist", "build", "target", "vendor"}
)


class ReproducerAgent:
    def __init__(self, services: AgentServices) -> None:
        self._services = services

    async def __call__(self, state: IncidentState) -> dict[str, Any]:
        services = self._services
        incident_id = str(state.get("incident_id", ""))
        started = time.monotonic()
        events: list[TraceEvent] = [
            await services.emit(
                state,
                node="reproducer",
                event_type="node_start",
                message="Reproducer started",
            )
        ]
        repo = Path(state.get("repo_path", ""))
        if not await asyncio.to_thread(repo.is_dir):
            raise AgentError("Reproducer requires a hydrated repository path")
        hypothesis = state.get("root_cause_hypothesis") or {}
        root_cause = str(hypothesis.get("root_cause", ""))
        if not root_cause:
            raise AgentError("Reproducer requires a root-cause hypothesis")

        profile = detect_project_runtime(repo, services.config.test_command_override)
        preflight_command = (
            dependency_preflight_command(repo) if profile.ecosystem == "python" else None
        )
        if preflight_command is not None:
            preflight = await services.sandbox.run(
                str(repo),
                preflight_command,
                15,
                {"incident": incident_id, "phase": "dependency-preflight"},
            )
            if preflight.timed_out or preflight.exit_code != 0:
                detail = (preflight.stderr or preflight.stdout).strip()[:4000]
                failure = (
                    "Sandbox dependency preflight failed; declared project "
                    f"dependencies are unavailable: {detail or 'no output'}"
                )
                events.append(
                    await services.emit(
                        state,
                        node="reproducer",
                        event_type="error",
                        message="Sandbox dependency preflight failed",
                        data={
                            "exit_code": preflight.exit_code,
                            "timed_out": preflight.timed_out,
                            "stderr": preflight.stderr[:2000],
                        },
                    )
                )
                return {
                    "repro_verified": False,
                    "repro_script_path": None,
                    "repro_code": None,
                    "failure_reason": failure,
                    "status": "escalated",
                    "trace_events": events,
                }
        user_prompt = reproducer_prompt(
            error_summary=state.get("error_summary", ""),
            root_cause=root_cause,
            code_evidence=code_evidence_for_state(services, state),
            ecosystem=profile.ecosystem,
            test_runner=profile.test_runner,
            test_extension=profile.preferred_test_extension,
            test_dir=profile.preferred_test_dir,
            runtime_profile=runtime_profile_prompt(profile),
        )
        try:
            plan = await services.llm.complete_json(
                system_prompt=REPRODUCER_SYSTEM,
                user_prompt=user_prompt,
                response_model=ReproPlan,
            )
        except Exception as exc:
            events.append(
                await services.emit(
                    state,
                    node="reproducer",
                    event_type="error",
                    message=f"Reproducer LLM failed: {exc}",
                )
            )
            raise AgentError("Reproducer LLM failed") from exc

        test_path = _safe_test_path(repo, plan.test_path, profile)
        if test_path is None:
            events.append(
                await services.emit(
                    state,
                    node="reproducer",
                    event_type="error",
                    message="Reproducer generated an unsafe test path",
                )
            )
            return {
                "repro_verified": False,
                "repro_script_path": None,
                "repro_code": None,
                "failure_reason": "Unsafe reproduction test path",
                "status": "escalated",
                "trace_events": events,
            }

        target = repo / test_path
        target.parent.mkdir(parents=True, exist_ok=True)
        command = profile.repro_command(test_path)
        expected_failure = plan.expected_failure or str(
            hypothesis.get("expected_failure_signature", "")
        )
        combined = ""
        mismatch = "Reproduction did not run"
        result: SandboxResult | None = None
        verified = False
        for attempt in range(2):
            if attempt:
                try:
                    plan = await services.llm.complete_json(
                        system_prompt=REPRODUCER_SYSTEM,
                        user_prompt=reproducer_repair_prompt(
                            original_prompt=user_prompt,
                            previous_code=plan.test_code,
                            failure_output=combined,
                            mismatch=mismatch,
                            exception_type=str(state.get("exception_type", "")),
                            test_path=test_path,
                        ),
                        response_model=ReproPlan,
                    )
                except Exception as exc:
                    events.append(
                        await services.emit(
                            state,
                            node="reproducer",
                            event_type="error",
                            message=f"Reproducer repair LLM failed: {exc}",
                        )
                    )
                    break
                expected_failure = plan.expected_failure or str(
                    hypothesis.get("expected_failure_signature", "")
                )
                events.append(
                    await services.emit(
                        state,
                        node="reproducer",
                        event_type="tool_call",
                        message=f"Generated corrected reproduction test at {test_path}",
                        data={"test_path": test_path},
                    )
                )
            target.write_text(plan.test_code, encoding="utf-8")
            if attempt == 0:
                events.append(
                    await services.emit(
                        state,
                        node="reproducer",
                        event_type="tool_call",
                        message=f"Generated reproduction test at {test_path}",
                        data={"test_path": test_path},
                    )
                )
            result = await services.sandbox.run(
                str(repo),
                command,
                25,
                {"incident": incident_id, "phase": "reproducer"},
                profile.include_node_modules,
            )
            combined = f"{result.stdout}\n{result.stderr}"
            outcome = _reproduction_mismatch(
                combined,
                exit_code=result.exit_code,
                timed_out=result.timed_out,
                expected_exception=str(state.get("exception_type", "")),
                expected_failure=expected_failure,
            )
            mismatch = outcome or ""
            verified = outcome is None
            events.append(
                await services.emit(
                    state,
                    node="reproducer",
                    event_type="sandbox_output",
                    message=(
                        "Reproduction test failed as expected"
                        if verified
                        else "Reproduction test did not prove the bug"
                    ),
                    duration_ms=elapsed_ms(started),
                    data={
                        "exit_code": result.exit_code,
                        "timed_out": result.timed_out,
                        "stderr": result.stderr[:2000],
                    },
                )
            )
            if verified or not _repairable_reproduction(mismatch):
                break
        assert result is not None
        if not verified:
            events.append(
                await services.emit(
                    state,
                    node="reproducer",
                    event_type="error",
                    message=f"Could not verify a failing reproduction: {mismatch}",
                    data={"expected_failure": expected_failure[:500]},
                )
            )
            return {
                "repro_verified": False,
                "repro_script_path": test_path,
                "repro_code": plan.test_code,
                "repro_expected_failure": expected_failure,
                "repro_stdout": result.stdout[: self._services.settings.agent_max_tool_chars],
                "repro_stderr": result.stderr[: self._services.settings.agent_max_tool_chars],
                "failure_reason": mismatch,
                "status": "escalated",
                "trace_events": events,
            }

        events.append(
            await services.emit(
                state,
                node="reproducer",
                event_type="node_end",
                message="Failing reproduction verified in the sandbox",
                duration_ms=elapsed_ms(started),
            )
        )
        return {
            "repro_verified": True,
            "repro_script_path": test_path,
            "repro_code": plan.test_code,
            "repro_expected_failure": expected_failure,
            "repro_stdout": result.stdout[: self._services.settings.agent_max_tool_chars],
            "repro_stderr": result.stderr[: self._services.settings.agent_max_tool_chars],
            "status": "reproducing",
            "trace_events": events,
        }


def _repairable_reproduction(mismatch: str | None) -> bool:
    if mismatch is None:
        return False
    lowered = mismatch.lower()
    return "environment" not in lowered and "timed out" not in lowered


def _safe_test_path(
    repo: Path,
    value: str,
    profile: ProjectRuntimeProfile,
) -> str | None:
    path = PurePosixPath(value.replace("\\", "/"))
    if path.is_absolute() or ".." in path.parts or not path.parts:
        return None
    if path.suffix.lower() not in _ALLOWED_TEST_EXTENSIONS:
        return None
    if any(part in _EXCLUDED_TEST_DIRS for part in path.parts):
        return None
    if path.parts[0] not in _ALLOWED_TEST_DIRS:
        allowed_root = profile.preferred_test_dir.strip("/")
        if allowed_root not in {"", "."}:
            prefix = allowed_root.split("/")[0]
            if path.parts[0] != prefix:
                return None
    root = repo.resolve()
    target = root / path
    try:
        resolved = target.resolve()
    except OSError:
        return None
    if not resolved.is_relative_to(root) or resolved.exists() or target.is_symlink():
        return None
    return path.as_posix()


_INFRASTRUCTURE_FAILURE_MARKERS = (
    "modulenotfounderror",
    "importerror",
    "no module named",
    "syntaxerror",
    "indentationerror",
    "error collecting",
    "errors during collection",
    "cannot find module",
    "module_not_found",
    "no tests ran",
    "collected 0 items",
    "test suite failed to run",
    "error: could not compile",
    "error: failed to compile",
    "linker command failed",
    "no such file or directory",
)


def _reproduction_mismatch(
    output: str,
    *,
    exit_code: int | None,
    timed_out: bool,
    expected_exception: str,
    expected_failure: str,
) -> str | None:
    if timed_out:
        return "Reproduction timed out before proving the application bug"
    if exit_code in (None, 0):
        return "Reproduction test did not fail before the patch"
    lowered = output.lower()
    for marker in _INFRASTRUCTURE_FAILURE_MARKERS:
        if marker in lowered:
            return (
                "Reproduction failed before reaching application code "
                f"({marker}); fix the sandbox environment or test setup first"
            )
    if not _looks_like_test_failure(output):
        return "Reproduction did not produce a test failure"
    expected = expected_exception.strip().split(".")[-1]
    if expected:
        observed = set(_EXCEPTION_NAME.findall(output))
        observed.discard("AssertionError")
        if observed and expected not in observed:
            return (
                "Reproduction failed with "
                f"{', '.join(sorted(observed))}, not the incident's {expected}"
            )
    if expected_failure and not _matches_signature(output, expected_failure):
        return "Reproduction failure did not match the expected failure signature"
    return None


def _matches_signature(output: str, expected_failure: str) -> bool:
    lowered = output.lower()
    tokens = [
        token
        for token in re.findall(r"[a-zA-Z_][a-zA-Z0-9_.-]{2,}", expected_failure.lower())
        if token
        not in {
            "the",
            "and",
            "with",
            "from",
            "that",
            "this",
            "should",
            "would",
            "expected",
            "failure",
            "error",
            "assert",
        }
    ]
    if not tokens:
        return True
    return any(token in lowered for token in tokens[:8])


_EXCEPTION_NAME = re.compile(r"\b([A-Z][A-Za-z0-9_.]*(?:Error|Exception))\b")


def _looks_like_test_failure(output: str) -> bool:
    lowered = output.lower()
    return any(
        marker in lowered
        for marker in (
            "failed",
            "assertionerror",
            "err_assertion",
            "not ok ",
            "fail ",
            "error:",
        )
    )
