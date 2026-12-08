from __future__ import annotations

import asyncio
import os
from pathlib import Path

import pytest

from app.config import Settings
from app.core.config_resolver import ResolvedProjectConfig
from app.sandbox.diff_guard import DiffGuard
from app.sandbox.runner import SandboxRunner
from app.tools.git_ops import GitOps
from app.tools.github_pr import GitHubPRClient, IncidentPRContext

pytestmark = [pytest.mark.integration, pytest.mark.dod]

DEFAULT_REPO_URL = "https://github.com/haiser1/VeriFix.git"

def _demo_layout(repo: Path) -> tuple[Path, str]:
    nested = repo / "demo-target-service"
    if nested.is_dir():
        return nested, "demo-target-service/"
    return repo, ""


def _sample_patch(prefix: str) -> str:
    path = f"{prefix}tests/test_phase2_smoke.py"
    return (
        f"diff --git a/{path} b/{path}\n"
        "new file mode 100644\n"
        "--- /dev/null\n"
        f"+++ b/{path}\n"
        "@@ -0,0 +1,3 @@\n"
        "+def test_phase2_smoke() -> None:\n"
        "+    assert True\n"
        "+\n"
    )


def test_phase2_dod(sandbox_runner: SandboxRunner, tmp_path: Path) -> None:
    if os.environ.get("VERIFIX_RUN_DOD") != "1":
        pytest.skip("Set VERIFIX_RUN_DOD=1 to run the Phase 2 DoD check")
    base_commit = os.environ.get("VERIFIX_DOD_BASE_COMMIT", "").strip()
    if not base_commit:
        pytest.skip("Set VERIFIX_DOD_BASE_COMMIT to a specific commit SHA")
    repo_url = os.environ.get("VERIFIX_DOD_REPO_URL", DEFAULT_REPO_URL)

    settings = Settings(
        workspace_root=str(tmp_path / "workspaces"),
        allowed_git_hosts="github.com",
        allow_local_repos=False,
        git_timeout_seconds=180,
        github_pr_base_branch="main",
    )
    config = ResolvedProjectConfig(
        repo_url=repo_url,
        default_branch=settings.github_pr_base_branch,
        github_token=(
            settings.github_token.get_secret_value()
            if settings.github_token is not None
            else None
        ),
    )
    ops = GitOps(settings)
    info = asyncio.run(
        ops.clone(
            repo_url, "phase2-dod", base_commit=base_commit, config=config
        )
    )
    repo = Path(info.path)
    demo, patch_prefix = _demo_layout(repo)
    assert info.resolved_commit == base_commit
    assert demo.is_dir()

    baseline = sandbox_runner.run(
        demo,
        ["python", "-m", "pytest", "-q", "tests"],
        timeout_seconds=20,
        labels={"dod": "phase2-baseline"},
    )
    assert baseline.exit_code == 0, baseline.stderr
    assert baseline.timed_out is False
    assert baseline.duration_seconds < 5

    guard = DiffGuard(settings)
    sample_patch = _sample_patch(patch_prefix)
    validation = guard.validate(repo, sample_patch)
    assert validation.passed is True, validation.errors
    guard.apply(repo, sample_patch)

    patched = sandbox_runner.run(
        demo,
        ["python", "-m", "pytest", "-q", "tests/test_phase2_smoke.py"],
        timeout_seconds=20,
        labels={"dod": "phase2-patched"},
    )
    assert patched.exit_code == 0, patched.stderr
    assert patched.duration_seconds < 5

    branch = asyncio.run(ops.create_branch(repo, "phase2dod"))
    assert branch == "fix/sre-copilot-phase2do"
    sha = asyncio.run(ops.commit_all(repo, "test: verify phase 2 sandbox remediation"))
    assert len(sha) == 40

    if os.environ.get("VERIFIX_DOD_PUSH") == "1":
        asyncio.run(ops.push_branch(repo, branch, config=config))

    if os.environ.get("VERIFIX_DOD_PR") == "1":
        context = IncidentPRContext(
            incident_id="phase2dod",
            fingerprint="phase2-dod",
            exception_type="Phase2Verification",
            error_summary="Phase 2 end-to-end sandbox and PR check",
            root_cause_hypothesis="Verification only; no production defect.",
            repro_verified=True,
            repro_summary="Baseline sandbox tests executed successfully.",
            patch_summary="Adds a smoke test after passing DiffGuard validation.",
            files_changed=validation.files_changed,
            attempts=1,
            confidence_score=0.99,
            verification_summary="Sandbox tests pass on the patched tree.",
            tests_passed=True,
        )

        async def create_pr() -> str:
            client = GitHubPRClient(settings, config)
            try:
                result = await client.create_incident_pr(repo_url, branch, context)
                return result.url
            finally:
                await client.aclose()

        pr_url = asyncio.run(create_pr())
        assert pr_url.startswith("https://github.com/")
        print(f"Phase 2 DoD PR: {pr_url}")
