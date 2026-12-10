from __future__ import annotations

import uuid
from pathlib import Path
from typing import Any

import pytest

from app.config import Settings
from app.sandbox.dependency_probe import dependency_preflight_command
from app.sandbox.runner import SandboxRunner

pytestmark = pytest.mark.integration

REPO_ROOT = Path(__file__).resolve().parents[2]
DEMO_DIR = REPO_ROOT / "demo-target-service"


def test_runs_demo_pytest_under_five_seconds(sandbox_runner: SandboxRunner) -> None:
    if not DEMO_DIR.is_dir():
        pytest.skip("demo-target-service is not available")

    result = sandbox_runner.run(
        DEMO_DIR,
        ["python", "-m", "pytest", "-q", "tests"],
        timeout_seconds=20,
        labels={"test": "demo-pytest"},
    )

    assert result.timed_out is False
    assert result.exit_code == 0, result.stderr
    assert result.duration_seconds < 5


def test_demo_declared_dependencies_import_in_sandbox(
    sandbox_runner: SandboxRunner,
) -> None:
    if not DEMO_DIR.is_dir():
        pytest.skip("demo-target-service is not available")
    command = dependency_preflight_command(DEMO_DIR)
    assert command is not None

    result = sandbox_runner.run(
        DEMO_DIR,
        command,
        timeout_seconds=15,
        labels={"test": "dependency-preflight"},
    )

    assert result.timed_out is False
    assert result.exit_code == 0, result.stderr


def test_network_isolation(sandbox_runner: SandboxRunner, tmp_path: Path) -> None:
    workspace = tmp_path / "network"
    workspace.mkdir()
    (workspace / "check_network.py").write_text(
        "import socket\n"
        "try:\n"
        "    socket.create_connection(('1.1.1.1', 53), timeout=2)\n"
        "except OSError:\n"
        "    raise SystemExit(0)\n"
        "raise SystemExit(1)\n",
        encoding="utf-8",
    )

    result = sandbox_runner.run(workspace, ["python", "check_network.py"])

    assert result.exit_code == 0, result.stderr


def test_timeout_kills_and_removes_container(
    sandbox_settings: Settings,
    docker_client: Any,
    tmp_path: Path,
) -> None:
    settings = sandbox_settings.model_copy(update={"sandbox_timeout_seconds": 2})
    runner = SandboxRunner(settings, client=docker_client)
    workspace = tmp_path / "timeout"
    workspace.mkdir()
    marker = uuid.uuid4().hex

    result = runner.run(
        workspace,
        ["python", "-c", "import time; time.sleep(30)"],
        timeout_seconds=2,
        labels={"test_run": marker},
    )

    assert result.timed_out is True
    assert result.duration_seconds < 10
    leftovers = docker_client.containers.list(
        all=True,
        filters={"label": f"test_run={marker}"},
    )
    assert leftovers == []


def test_sandbox_cleans_up_after_failure(
    sandbox_runner: SandboxRunner,
    docker_client: Any,
    tmp_path: Path,
) -> None:
    workspace = tmp_path / "failure"
    workspace.mkdir()
    marker = uuid.uuid4().hex

    result = sandbox_runner.run(
        workspace,
        ["python", "-c", "raise SystemExit(3)"],
        labels={"test_run": marker},
    )

    assert result.exit_code == 3
    leftovers = docker_client.containers.list(
        all=True,
        filters={"label": f"test_run={marker}"},
    )
    assert leftovers == []
