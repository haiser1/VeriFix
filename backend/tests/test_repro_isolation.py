"""Isolation of generated reproduction tests under ``.verifix/repro/``.

A repo ``tests/conftest.py`` (DB setup, autouse fixtures) must never gate the
generated reproduction test, and the reproduction must never leak into the
repo's own test tree or into a patch/commit.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

from app.agents.reproducer import _safe_test_path
from app.config import Settings
from app.sandbox.diff_guard import DiffGuard, DiffGuardError
from app.sandbox.project_detector import (
    REPRO_ISOLATION_DIR,
    ProjectRuntimeProfile,
    detect_project_runtime,
)


def _python_profile(repo: Path) -> ProjectRuntimeProfile:
    (repo / "requirements.txt").write_text("pytest\n", encoding="utf-8")
    return detect_project_runtime(repo)


def test_safe_test_path_uses_isolated_dir(tmp_path: Path) -> None:
    profile = _python_profile(tmp_path)

    path = _safe_test_path(tmp_path, "tests/test_repro.py", profile, "incident-1")

    assert path == f"{REPRO_ISOLATION_DIR}/test_verifix_repro_incident1.py"


def test_safe_test_path_never_collides_with_repo_test_tree(tmp_path: Path) -> None:
    profile = _python_profile(tmp_path)
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_repro.py").write_text("# repo test\n", encoding="utf-8")

    path = _safe_test_path(tmp_path, "tests/test_repro.py", profile, "incident-1")

    assert path is not None
    assert path.startswith(f"{REPRO_ISOLATION_DIR}/")
    assert (tmp_path / "tests" / "test_repro.py").read_text(encoding="utf-8") == "# repo test\n"


def test_safe_test_path_reuses_its_own_scoped_file_and_never_a_repo_file(
    tmp_path: Path,
) -> None:
    profile = _python_profile(tmp_path)
    scoped = tmp_path / REPRO_ISOLATION_DIR / "test_verifix_repro_incident1.py"
    scoped.parent.mkdir(parents=True)
    scoped.write_text("# stale attempt\n", encoding="utf-8")

    # The isolation directory is owned by VeriFix and the name embeds the
    # incident id, so a rerun rewrites its own file instead of accumulating
    # ``_2``, ``_3`` copies.
    assert (
        _safe_test_path(tmp_path, "tests/test_repro.py", profile, "incident-1")
        == f"{REPRO_ISOLATION_DIR}/test_verifix_repro_incident1.py"
    )


def test_safe_test_path_suffixes_a_pre_existing_non_python_repro(tmp_path: Path) -> None:
    (tmp_path / "go.mod").write_text("module example.com/orders\n\ngo 1.22\n", encoding="utf-8")
    profile = detect_project_runtime(tmp_path)
    (tmp_path / "repro_test.go").write_text("package orders\n", encoding="utf-8")

    path = _safe_test_path(tmp_path, "repro_test.go", profile, "incident-go")

    assert path == "repro_test_2.go"
    assert (tmp_path / "repro_test.go").read_text(encoding="utf-8") == "package orders\n"


def test_safe_test_path_keeps_non_python_layout(tmp_path: Path) -> None:
    (tmp_path / "go.mod").write_text("module example.com/orders\n\ngo 1.22\n", encoding="utf-8")
    profile = detect_project_runtime(tmp_path)

    path = _safe_test_path(tmp_path, "repro_test.go", profile, "incident-go")

    assert path == "repro_test.go"


def test_safe_test_path_rejects_traversal(tmp_path: Path) -> None:
    profile = _python_profile(tmp_path)

    assert _safe_test_path(tmp_path, "../evil.py", profile, "incident-1") is None
    assert _safe_test_path(tmp_path, "/etc/evil.py", profile, "incident-1") is None


def test_repro_command_isolates_pytest_but_full_suite_does_not(tmp_path: Path) -> None:
    profile = _python_profile(tmp_path)

    repro = profile.repro_command(f"{REPRO_ISOLATION_DIR}/test_verifix_repro_abc.py")

    assert repro[:3] == ["python", "-m", "pytest"]
    assert f"--confcutdir={REPRO_ISOLATION_DIR}" in repro
    assert "--noconftest" not in repro
    assert "--noconftest" not in profile.verify_command
    assert not any(arg.startswith("--confcutdir") for arg in profile.verify_command)


def test_repro_command_leaves_repo_test_paths_unpinned(tmp_path: Path) -> None:
    profile = _python_profile(tmp_path)

    command = profile.repro_command("tests/test_repro.py")

    assert command == ["python", "-m", "pytest", "-q", "--tb=short", "tests/test_repro.py"]


def test_diff_guard_rejects_artifact_paths(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
    subprocess.run(["git", "config", "user.email", "t@example.com"], cwd=repo, check=True)
    subprocess.run(["git", "config", "user.name", "T"], cwd=repo, check=True)
    (repo / "app.py").write_text("VALUE = 1\n", encoding="utf-8")
    subprocess.run(["git", "add", "-A"], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-qm", "init"], cwd=repo, check=True)
    guard = DiffGuard(Settings(workspace_root=str(tmp_path)))
    patch = (
        "diff --git a/.verifix/repro/test_verifix_repro_x.py "
        "b/.verifix/repro/test_verifix_repro_x.py\n"
        "new file mode 100644\n"
        "--- /dev/null\n"
        "+++ b/.verifix/repro/test_verifix_repro_x.py\n"
        "@@ -0,0 +1,2 @@\n"
        "+def test_x():\n"
        "+    assert False\n"
    )

    validation = guard.validate(repo, patch)

    assert validation.passed is False
    assert any("Sandbox artifacts" in error for error in validation.errors)
    with pytest.raises(DiffGuardError, match="Sandbox artifacts"):
        guard.apply(repo, patch)


def test_conftest_isolation_smoke(tmp_path: Path) -> None:
    """The repro runs even when ``tests/conftest.py`` raises at import/setup."""
    repo = tmp_path / "repo"
    (repo / "tests").mkdir(parents=True)
    (repo / "tests" / "conftest.py").write_text(
        "import pytest\n\n\n"
        "@pytest.fixture(autouse=True)\n"
        "def clean_db():\n"
        "    raise ValueError(\"invalid literal for int() with base 10: 'None'\")\n",
        encoding="utf-8",
    )
    (repo / "orders.py").write_text("def total():\n    return 1\n", encoding="utf-8")
    repro = repo / REPRO_ISOLATION_DIR / "test_verifix_repro_abc.py"
    repro.parent.mkdir(parents=True)
    repro.write_text(
        "def test_total():\n    import orders\n\n    assert orders.total() == 1\n",
        encoding="utf-8",
    )
    profile = _python_profile(repo)

    command = [
        sys.executable,
        *profile.repro_command(f"{REPRO_ISOLATION_DIR}/{repro.name}")[1:],
    ]
    isolated = subprocess.run(command, cwd=repo, capture_output=True, text=True)

    assert isolated.returncode == 0, isolated.stdout + isolated.stderr
    broken = subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "tests"],
        cwd=repo,
        capture_output=True,
        text=True,
    )
    assert broken.returncode != 0


@pytest.mark.asyncio
async def test_verifier_gates_the_isolated_repro_before_the_suite(tmp_path: Path) -> None:
    from app.agents.common import AgentServices
    from app.agents.verifier import VerifierAgent
    from app.orchestrator.state import IncidentState
    from app.tools.git_ops import GitOps
    from tests.helpers_phase3 import (
        FakeLLM,
        FakeSandbox,
        RecordingPublisher,
        fake_config,
        make_repo,
        phase3_settings,
        sandbox_result,
    )

    repo = make_repo(tmp_path)
    sandbox = FakeSandbox([sandbox_result(1, stdout="1 failed, 3 passed")])
    settings = phase3_settings(tmp_path)
    agent = VerifierAgent(
        AgentServices(
            settings=settings,
            config=fake_config(),
            llm=FakeLLM([]),
            publisher=RecordingPublisher(),
            git=GitOps(settings),
            sandbox=sandbox,
        )
    )
    state: IncidentState = {
        "incident_id": "incident-1",
        "repo_path": str(repo),
        "patch_diff": "diff --git a/x b/x",
        "attempt_count": 1,
        "max_attempts": 3,
        "repro_verified": True,
        "repro_isolated": True,
        "repro_script_path": f"{REPRO_ISOLATION_DIR}/test_verifix_repro_incident1.py",
    }

    update = await agent(state)

    assert update["test_passed"] is False
    assert "Reproduction test still fails" in str(update["last_stderr"])
    assert len(sandbox.calls) == 1
    assert sandbox.calls[0]["labels"]["phase"] == "verify-repro"
    assert f"--confcutdir={REPRO_ISOLATION_DIR}" in sandbox.calls[0]["command"]
