from __future__ import annotations

import io
import tarfile
import threading
import time
from pathlib import Path
from typing import Any

import pytest
from docker.errors import ImageNotFound

from app.config import Settings
from app.sandbox.runner import SandboxError, SandboxImageMissing, SandboxRunner


class FakeContainer:
    def __init__(self) -> None:
        self.id = "fake-container-id"
        self.started = False
        self.removed = False
        self.remove_force: bool | None = None
        self.killed = False
        self.archive_bytes: bytes | None = None
        self._stdout = b"sandbox stdout\n"
        self._stderr = b"sandbox stderr\n"

    def put_archive(self, path: str, data: Any) -> bool:
        self.archive_bytes = data.read()
        return True

    def start(self) -> None:
        self.started = True

    def wait(self, timeout: int | None = None) -> dict[str, int]:
        return {"StatusCode": 0}

    def kill(self) -> None:
        self.killed = True

    def logs(self, stdout: bool = True, stderr: bool = True) -> bytes:
        return self._stdout if stdout else self._stderr

    def remove(self, force: bool = False) -> bool:
        self.removed = True
        self.remove_force = force
        return True


class BlockingContainer(FakeContainer):
    def __init__(self) -> None:
        super().__init__()
        self.kill_event = threading.Event()

    def wait(self, timeout: int | None = None) -> dict[str, int]:
        self.kill_event.wait(timeout=5)
        return {"StatusCode": 137}

    def kill(self) -> None:
        self.killed = True
        self.kill_event.set()


class FakeImages:
    def __init__(self, missing: bool = False) -> None:
        self.missing = missing

    def get(self, image: str) -> object:
        if self.missing:
            raise ImageNotFound(f"Image {image} not found")
        return object()


class FakeContainers:
    def __init__(self, container: FakeContainer) -> None:
        self.container = container
        self.create_image: str | None = None
        self.create_kwargs: dict[str, Any] = {}

    def create(self, image: str, **kwargs: Any) -> FakeContainer:
        self.create_image = image
        self.create_kwargs = kwargs
        return self.container


class FakeDockerClient:
    def __init__(
        self,
        container: FakeContainer | None = None,
        missing_image: bool = False,
    ) -> None:
        self.container = container or FakeContainer()
        self.images = FakeImages(missing=missing_image)
        self.containers = FakeContainers(self.container)
        self.closed = False

    def close(self) -> None:
        self.closed = True


@pytest.fixture
def workspace(tmp_path: Path) -> Path:
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    (workspace / "app.py").write_text("print('hello')\n", encoding="utf-8")
    return workspace


def _runner(client: FakeDockerClient, **overrides: Any) -> SandboxRunner:
    settings = Settings(workspace_root="/tmp/verifix-tests", **overrides)
    return SandboxRunner(settings, "verifix-fixture-python:latest", client=client)


def test_runner_enforces_isolation_limits(workspace: Path) -> None:
    client = FakeDockerClient()
    runner = _runner(client)

    result = runner.run(
        workspace,
        ["python", "-c", "print('hello')"],
        labels={"incident_id": "incident-123"},
    )

    kwargs = client.containers.create_kwargs
    assert kwargs["network_mode"] == "none"
    assert kwargs["mem_limit"] == "512m"
    assert kwargs["nano_cpus"] == 1_000_000_000
    assert kwargs["read_only"] is False
    assert kwargs["cap_drop"] == ["ALL"]
    assert kwargs["security_opt"] == ["no-new-privileges:true"]
    assert set(kwargs["environment"]) == {
        "CI",
        "ENV",
        "FLASK_ENV",
        "NODE_ENV",
        "TESTING",
        "SECRET_KEY",
        "DATABASE_URL",
    }
    assert kwargs["working_dir"] == "/workspace"
    assert kwargs["labels"]["verifix.sandbox"] == "true"
    assert kwargs["labels"]["incident_id"] == "incident-123"
    assert client.container.started
    assert client.container.removed
    assert client.container.remove_force is True
    assert result.exit_code == 0
    assert result.timed_out is False
    assert result.container_id == "fake-container-id"


def test_runner_streams_workspace_and_excludes_caches(workspace: Path) -> None:
    (workspace / "pkg").mkdir()
    (workspace / "pkg" / "mod.py").write_text("x = 1\n", encoding="utf-8")
    (workspace / ".git").mkdir()
    (workspace / ".git" / "config").write_text("[core]\n", encoding="utf-8")
    (workspace / ".venv").mkdir()
    (workspace / ".venv" / "secret").write_text("secret\n", encoding="utf-8")
    (workspace / "node_modules").mkdir()
    (workspace / "node_modules" / "x.js").write_text("x\n", encoding="utf-8")
    client = FakeDockerClient()
    runner = _runner(client)

    runner.run(workspace, ["python", "-m", "pytest"])

    assert client.container.archive_bytes is not None
    with tarfile.open(fileobj=io.BytesIO(client.container.archive_bytes)) as archive:
        names = set(archive.getnames())
        pkg = archive.getmember("pkg") if "pkg" in names else None
    assert "app.py" in names
    assert not any(name.startswith((".git/", ".venv/", "node_modules/")) for name in names)
    assert pkg is not None and pkg.isdir()
    assert (pkg.uid, pkg.gid) == (1000, 1000)


def test_runner_scrubs_output(workspace: Path) -> None:
    container = FakeContainer()
    container._stdout = b"contact alice@example.com\nAuthorization: Bearer abc123\n"
    container._stderr = b"password=hunter2\n"
    client = FakeDockerClient(container=container)
    runner = _runner(client)

    result = runner.run(workspace, ["python", "app.py"])

    assert "alice@example.com" not in result.stdout
    assert "abc123" not in result.stdout
    assert "hunter2" not in result.stderr
    assert "[REDACTED" in result.stdout


def test_runner_enforces_timeout_and_cleans_up(workspace: Path) -> None:
    container = BlockingContainer()
    client = FakeDockerClient(container=container)
    runner = _runner(client, sandbox_timeout_seconds=1)

    started = time.monotonic()
    result = runner.run(workspace, ["python", "-c", "import time; time.sleep(30)"])
    elapsed = time.monotonic() - started

    assert result.timed_out is True
    assert result.exit_code == 137
    assert elapsed < 4
    assert container.killed
    assert container.removed


def test_runner_never_exceeds_configured_timeout(workspace: Path) -> None:
    container = BlockingContainer()
    client = FakeDockerClient(container=container)
    runner = _runner(client, sandbox_timeout_seconds=1)

    started = time.monotonic()
    result = runner.run(
        workspace,
        ["python", "-c", "import time; time.sleep(30)"],
        timeout_seconds=60,
    )

    assert result.timed_out is True
    assert time.monotonic() - started < 4


def test_runner_raises_for_missing_image(workspace: Path) -> None:
    client = FakeDockerClient(missing_image=True)
    runner = _runner(client)

    with pytest.raises(SandboxImageMissing, match="docker build"):
        runner.run(workspace, ["python", "app.py"])
    assert client.containers.create_image is None


def test_runner_rejects_invalid_workspace_and_command(tmp_path: Path) -> None:
    runner = _runner(FakeDockerClient())
    with pytest.raises(SandboxError, match="not a directory"):
        runner.run(tmp_path / "missing", ["python", "app.py"])
    with pytest.raises(SandboxError, match="non-empty"):
        runner.run(tmp_path, [])
    with pytest.raises(SandboxError, match="non-empty"):
        runner.run(tmp_path, ["python", ""])


def test_runner_does_not_close_injected_client(workspace: Path) -> None:
    client = FakeDockerClient()
    runner = _runner(client)
    runner.close()
    assert client.closed is False


class ArtifactContainer(FakeContainer):
    def __init__(self, files: dict[str, bytes]) -> None:
        super().__init__()
        self.files = files

    def get_archive(self, path: str) -> tuple[list[bytes], dict[str, Any]]:
        relative = path.removeprefix("/workspace/")
        if relative not in self.files:
            raise FileNotFoundError(relative)
        buffer = io.BytesIO()
        with tarfile.open(fileobj=buffer, mode="w") as archive:
            info = tarfile.TarInfo(name=relative)
            payload = self.files[relative]
            info.size = len(payload)
            archive.addfile(info, io.BytesIO(payload))
        return [buffer.getvalue()], {"name": relative}


def test_runner_returns_requested_artifacts(workspace: Path) -> None:
    report = b"<testsuite><testcase name='t'/></testsuite>"
    container = ArtifactContainer({".verifix/reports/run-1-baseline.xml": report})
    client = FakeDockerClient(container=container)
    runner = _runner(client)

    result = runner.run(
        workspace,
        ["python", "-m", "pytest"],
        artifact_paths=[".verifix/reports/run-1-baseline.xml", ".verifix/reports/missing.xml"],
    )

    assert result.artifacts == {".verifix/reports/run-1-baseline.xml": report.decode()}
    assert container.removed and container.remove_force is True


def test_runner_tolerates_a_missing_artifact(workspace: Path) -> None:
    client = FakeDockerClient(container=ArtifactContainer({}))
    runner = _runner(client)

    result = runner.run(
        workspace,
        ["python", "-m", "pytest"],
        artifact_paths=[".verifix/reports/run-1-baseline.xml"],
    )

    assert result.artifacts == {}
    assert result.exit_code == 0
