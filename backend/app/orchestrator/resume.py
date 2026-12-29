"""Checkpoint-based retry helpers for the remediation graph."""

from __future__ import annotations

from pathlib import Path, PurePosixPath
from typing import Any, Literal, cast

from app.config import Settings
from app.orchestrator.state import IncidentState
from app.sandbox.diff_guard import DiffGuard, DiffGuardError

RETRYABLE_STAGES = ("triage", "reproduce", "patch", "verify", "open_pr")

_STAGE_STATUS = {
    "triage": "triaging",
    "reproduce": "reproducing",
    "patch": "patching",
    "verify": "verifying",
    "open_pr": "verifying",
}


def resume_stage(snapshot: Any) -> str | None:
    """Return the stage to resume, using the pending node or checkpoint state."""
    if snapshot is None:
        return None
    values = snapshot.values if isinstance(snapshot.values, dict) else {}
    pending = tuple(getattr(snapshot, "next", ()) or ())
    if pending:
        node = str(pending[0])
        if node in RETRYABLE_STAGES:
            return node
        if node != "escalate":
            return None
    return _stage_from_values(values)


def hydrate_retry_repo(
    repo_path: str,
    values: dict[str, Any],
    stage: str,
    settings: Settings,
) -> str:
    """Recreate the files a resumed stage needs in a fresh clone.

    Returns the effective stage, falling back to an earlier stage when the
    previous reproduction or patch cannot be restored safely.
    """
    if stage not in {"patch", "verify", "open_pr"}:
        return stage

    repro_path = values.get("repro_script_path")
    repro_code = values.get("repro_code")
    if not (
        isinstance(repro_path, str)
        and isinstance(repro_code, str)
        and repro_code.strip()
        and _write_repro(repo_path, repro_path, repro_code)
    ):
        return "reproduce" if values.get("root_cause_hypothesis") else "triage"

    if stage in {"verify", "open_pr"}:
        patch_diff = values.get("patch_diff")
        if not isinstance(patch_diff, str) or not patch_diff.strip():
            return "patch"
        try:
            DiffGuard(settings, protected_paths=[repro_path]).apply(repo_path, patch_diff)
        except DiffGuardError:
            return "patch"

    return stage


def retry_state(
    values: dict[str, Any],
    *,
    stage: str,
    repo_path: str,
    run_id: str,
    max_attempts: int,
    pr_mode: Literal["real", "simulated"] = "real",
) -> IncidentState:
    """Copy prior evidence into a new run without carrying stale failures."""
    state = dict(values)
    state.update(
        {
            "run_id": run_id,
            "repo_path": repo_path,
            "resume_from": stage,
            "trace_events": [],
            "attempt_count": 0,
            "max_attempts": max_attempts,
            "failure_reason": "",
            "last_error_hash": "",
            "test_passed": False,
            "pr_url": None,
            "pr_mode": pr_mode,
            "pr_title": "",
            "pr_body": "",
            "is_draft": False,
            "status": _STAGE_STATUS[stage],
        }
    )

    if stage in {"triage", "reproduce"}:
        state.update(
            {
                "patch_diff": None,
                "test_passed": False,
                "confidence_score": 0.0,
                "confidence_components": {},
                "files_changed": [],
                "patch_summary": "",
                "verification_summary": "",
                "verification_stdout": "",
                "verification_stderr": "",
                "last_failed_tests": [],
                "branch_name": "",
            }
        )

    if stage == "verify":
        state.update(
            {
                "test_passed": False,
                "verification_verified": False,
                "suite_diff": {},
                "confidence_score": 0.0,
                "confidence_components": {},
            }
        )

    if stage == "reproduce":
        state.update(
            {
                "repro_verified": False,
                "repro_script_path": None,
                "repro_isolated": False,
                "repro_code": None,
                "repro_expected_failure": "",
                "repro_stdout": "",
                "repro_stderr": "",
            }
        )

    if stage == "patch":
        state.update(
            {
                "patch_diff": None,
                "files_changed": [],
                "patch_summary": "",
                "test_passed": False,
                "confidence_score": 0.0,
                "confidence_components": {},
            }
        )

    if stage == "open_pr":
        state.update({"test_passed": True, "status": "verifying"})

    return cast(IncidentState, state)


def _stage_from_values(values: dict[str, Any]) -> str | None:
    if not values:
        return None
    if not values.get("root_cause_hypothesis"):
        return "triage"
    if not values.get("repro_verified"):
        return "reproduce"
    if not values.get("test_passed"):
        return "patch"
    if not values.get("pr_url"):
        return "open_pr"
    return None


def _write_repro(repo_path: str, relative_path: str, code: str) -> bool:
    path = PurePosixPath(relative_path.replace("\\", "/"))
    if path.is_absolute() or ".." in path.parts or not path.parts:
        return False
    if path.parts[0] in {".git", ".venv", "venv", "node_modules"}:
        return False
    root = Path(repo_path).resolve()
    target = (root / path).resolve()
    if not target.is_relative_to(root):
        return False
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(code, encoding="utf-8")
    return True
