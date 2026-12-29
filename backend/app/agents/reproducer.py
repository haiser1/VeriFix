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
from app.sandbox.project_detector import (
    REPRO_ISOLATION_DIR,
    ProjectRuntimeProfile,
    detect_project_runtime,
)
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
# Only these extensions may carry an incident-scoped name. Elsewhere the file
# name is part of the contract (a Java class, a C# type, a Go test package),
# so the model-provided name is kept.
_SCOPED_TEST_EXTENSIONS = frozenset(
    {".py", ".ts", ".tsx", ".mts", ".cts", ".js", ".jsx", ".mjs", ".cjs"}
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
                    duration_ms=elapsed_ms(started),
                )
            )
            raise AgentError("Reproducer LLM failed") from exc

        test_path = _safe_test_path(repo, plan.test_path, profile, incident_id)
        if test_path is None:
            events.append(
                await services.emit(
                    state,
                    node="reproducer",
                    event_type="error",
                    message="Reproducer generated an unsafe test path",
                    duration_ms=elapsed_ms(started),
                    data={"test_path": plan.test_path},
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
        repro_isolated = test_path.startswith(f"{REPRO_ISOLATION_DIR}/")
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
                            duration_ms=elapsed_ms(started),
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
                        data={"test_path": test_path, "repro_isolated": repro_isolated},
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
                        "repro_isolated": repro_isolated,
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
                    duration_ms=elapsed_ms(started),
                    data={"expected_failure": expected_failure[:500]},
                )
            )
            return {
                "repro_verified": False,
                "repro_script_path": test_path,
                "repro_isolated": repro_isolated,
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
            "repro_isolated": repro_isolated,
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
    incident_id: str = "",
) -> str | None:
    """Resolve a deterministic, incident-scoped path for the repro test.

    Pytest reproductions are written to ``.verifix/repro/`` so the repo's own
    ``tests/conftest.py`` never gates them (the repro command pins
    ``--confcutdir``). The filename is derived from the incident id so a rerun
    reuses the same path instead of leaving stale ``test_repro_2.py`` files
    behind. A pre-existing file is never overwritten: an existing
    incident-scoped path gets a numeric suffix.
    """
    path = PurePosixPath(value.replace("\\", "/"))
    if path.is_absolute() or ".." in path.parts or not path.parts:
        return None
    if path.suffix.lower() not in _ALLOWED_TEST_EXTENSIONS:
        return None
    if any(part in _EXCLUDED_TEST_DIRS for part in path.parts):
        return None
    isolated = path.suffix.lower() == ".py"
    if isolated:
        scoped = PurePosixPath(REPRO_ISOLATION_DIR, _incident_scoped_test_name(path, incident_id))
    else:
        if path.parts[0] not in _ALLOWED_TEST_DIRS:
            allowed_root = profile.preferred_test_dir.strip("/")
            if allowed_root not in {"", "."}:
                prefix = allowed_root.split("/")[0]
                if path.parts[0] != prefix:
                    return None
        scoped = path.with_name(_incident_scoped_test_name(path, incident_id))
    root = repo.resolve()
    if scoped != path:
        # The incident-scoped name belongs to this incident, so a rerun reuses
        # (and rewrites) the same file instead of leaving ``_2``, ``_3`` copies
        # behind. A repo file is never touched: the name is derived from the
        # incident id (and, for Python, from the isolation directory).
        target = root / scoped
        try:
            resolved = target.resolve()
        except OSError:
            return None
        if not resolved.is_relative_to(root) or target.is_symlink():
            return None
        return scoped.as_posix()
    return _first_free_path(root, scoped)


def _first_free_path(root: Path, scoped: PurePosixPath) -> str | None:
    for attempt in range(1, 100):
        candidate = (
            scoped
            if attempt == 1
            else scoped.with_name(f"{scoped.stem}_{attempt}{scoped.suffix}")
        )
        target = root / candidate
        try:
            resolved = target.resolve()
        except OSError:
            return None
        if not resolved.is_relative_to(root):
            return None
        if not resolved.exists() and not target.is_symlink():
            return candidate.as_posix()
    return None


def _incident_scoped_test_name(path: PurePosixPath, incident_id: str) -> str:
    """Filename for the repro test, scoped to the incident when we can."""
    if path.suffix.lower() not in _SCOPED_TEST_EXTENSIONS:
        return path.name
    suffix = path.suffix or ".py"
    short_id = re.sub(r"[^0-9a-zA-Z]", "", incident_id)[:12].lower()
    if not short_id:
        return path.name
    stem = re.sub(r"^test[_-]?repro", "", path.stem, flags=re.IGNORECASE).strip("_")
    if stem and stem.lower() != "verifix_repro":
        return f"test_verifix_repro_{short_id}_{stem}{suffix}"
    return f"test_verifix_repro_{short_id}{suffix}"


_INFRASTRUCTURE_FAILURE_MARKERS = (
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

# A missing module can mean two very different things: a dependency the
# sandbox image never installed (an environment problem), or an import the
# generated test invented that the repository does not export (a bad test).
# Only the second is worth repairing by rewriting the test, so the two are
# separated instead of lumped together.
_MISSING_MODULE_MARKERS = (
    "modulenotfounderror",
    "importerror",
    "no module named",
)


_ENVIRONMENT_FAILURE_MARKERS = (
    "error at setup",
    "error at teardown",
    "failed to create fixture",
    "fixture not found",
    "invalid literal for int() with base 10",
    "connection refused",
    "could not connect to server",
    "unable to open database file",
)

# Third-party packages the sandbox image is expected to provide. A missing one
# is an environment problem, not a mistake in the generated test.
_SANDBOX_PROVIDED_MODULES = (
    "sentry_sdk",
    "pytest",
    "httpx",
    "fastapi",
    "starlette",
    "pydantic",
    "uvicorn",
    "sqlalchemy",
    "docker",
    "jwt",
    "cryptography",
    "anyio",
)


def _missing_sandbox_dependency(output: str) -> str | None:
    """Return the sandbox-provided module named in a missing-module error."""
    lowered = output.lower()
    if not any(marker in lowered for marker in _MISSING_MODULE_MARKERS):
        return None
    for module in _SANDBOX_PROVIDED_MODULES:
        if module in lowered:
            return module
    return None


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
    missing_dependency = _missing_sandbox_dependency(output)
    if missing_dependency is not None:
        return (
            "Reproduction failed in the sandbox environment, not in application code "
            f"(the sandbox image does not provide '{missing_dependency}'); "
            "fix the sandbox environment before retrying"
        )
    for marker in _ENVIRONMENT_FAILURE_MARKERS:
        if marker in lowered:
            return (
                "Reproduction failed in the sandbox environment, not in application code "
                f"({marker}); fix the test setup or environment before retrying"
            )
    for marker in _INFRASTRUCTURE_FAILURE_MARKERS:
        if marker in lowered:
            return (
                "The generated reproduction test did not run, so it never reached "
                f"application code ({marker}); check the test's imports and "
                "fixtures against the repository"
            )
    for marker in _MISSING_MODULE_MARKERS:
        if marker in lowered:
            return (
                "The generated reproduction test did not run, so it never reached "
                f"application code ({marker}); check the test's imports against "
                "the repository"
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
