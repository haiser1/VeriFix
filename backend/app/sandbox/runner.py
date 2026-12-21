"""Ephemeral Docker sandbox execution.

Non-negotiable guardrails (AGENTS.md):
- ``network_mode="none"``
- ``mem_limit="512m"``
- ``nano_cpus=1_000_000_000``
- ``read_only=False`` with ephemeral container filesystem / tmpfs
- hard execution timeout of 30 seconds (configurable downward, never upward)
- guaranteed ``container.remove(force=True)`` in a ``finally`` block

The workspace is streamed into the container with ``put_archive`` rather than
bind-mounted from the host. This keeps host paths and credentials out of the
sandbox and works when the backend itself runs inside Docker.
"""

from __future__ import annotations

import asyncio
import io
import logging
import posixpath
import tarfile
import time
from collections.abc import Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FuturesTimeoutError
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import docker
from docker.errors import DockerException, ImageNotFound

from app.config import Settings
from app.ingestion.scrubber import scrub_text

logger = logging.getLogger(__name__)

_SANDBOX_WORKDIR = "/workspace"
_SANDBOX_UID = 1000
_SANDBOX_GID = 1000
SAFE_RUNTIME_ENV = {
    "CI": "true",
    "ENV": "testing",
    "FLASK_ENV": "testing",
    "NODE_ENV": "test",
    "TESTING": "1",
    "SECRET_KEY": "verifix-sandbox-dummy-secret",
    "DATABASE_URL": "sqlite:///:memory:",
}
_EXCLUDED_WORKSPACE_PARTS = frozenset(
    {
        ".git",
        ".venv",
        "venv",
        "node_modules",
        "__pycache__",
        ".pytest_cache",
        ".mypy_cache",
        ".ruff_cache",
        ".next",
    }
)


class SandboxError(RuntimeError):
    """Raised when the sandbox cannot be prepared or executed safely."""


class SandboxImageMissing(SandboxError):
    """Raised when the configured sandbox image has not been built."""


@dataclass(frozen=True)
class SandboxResult:
    exit_code: int | None
    stdout: str
    stderr: str
    timed_out: bool
    duration_seconds: float
    container_id: str
    # Text files requested with ``artifact_paths``, keyed by their sandbox path.
    # A missing or truncated report is simply absent here.
    artifacts: dict[str, str] = field(default_factory=dict)


def _sandbox_ownership(info: tarfile.TarInfo) -> tarfile.TarInfo:
    """Give the extracted tree to the sandbox user, not the host user."""
    info.uid = _SANDBOX_UID
    info.gid = _SANDBOX_GID
    info.uname = "verifix"
    info.gname = "verifix"
    return info


def _workspace_archive(workspace: Path, *, include_node_modules: bool = False) -> io.BytesIO:
    excluded = (
        _EXCLUDED_WORKSPACE_PARTS - {"node_modules"}
        if include_node_modules
        else _EXCLUDED_WORKSPACE_PARTS
    )
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w") as archive:
        for path in sorted(workspace.rglob("*")):
            relative = path.relative_to(workspace)
            if any(part in excluded for part in relative.parts):
                continue
            if path.is_dir() or path.is_file():
                archive.add(
                    path,
                    arcname=relative.as_posix(),
                    recursive=False,
                    filter=_sandbox_ownership,
                )
    buffer.seek(0)
    return buffer


def _read_artifacts(
    container: Any,
    paths: Sequence[str],
    max_chars: int,
) -> dict[str, str]:
    """Copy requested text files out of a finished container, best effort."""
    found: dict[str, str] = {}
    for path in paths:
        try:
            stream, _ = container.get_archive(posixpath.join(_SANDBOX_WORKDIR, path))
            raw = b"".join(chunk for chunk in stream)
        except Exception:  # noqa: BLE001 - a missing report must never fail a run
            continue
        with tarfile.open(fileobj=io.BytesIO(raw), mode="r") as archive:
            for member in archive.getmembers():
                if not member.isfile():
                    continue
                handle = archive.extractfile(member)
                if handle is not None:
                    found[path] = handle.read().decode("utf-8", errors="replace")[:max_chars]
                break
    return found


class SandboxRunner:
    def __init__(
        self,
        settings: Settings,
        image: str,
        client: Any | None = None,
    ) -> None:
        self._settings = settings
        self._image = image
        self._owns_client = client is None
        self._client: Any = client or docker.from_env()

    def close(self) -> None:
        if not self._owns_client:
            return
        try:
            self._client.close()
        except DockerException as exc:
            logger.warning("Failed to close Docker client: %s", exc)

    def run(
        self,
        workspace: str | Path,
        command: Sequence[str],
        timeout_seconds: int | None = None,
        labels: Mapping[str, str] | None = None,
        include_node_modules: bool = False,
        artifact_paths: Sequence[str] = (),
    ) -> SandboxResult:
        workspace_path = Path(workspace).resolve()
        if not workspace_path.is_dir():
            raise SandboxError(f"Sandbox workspace is not a directory: {workspace_path}")
        if not command or any(not isinstance(part, str) or not part for part in command):
            raise SandboxError("Sandbox command must be a non-empty sequence of strings")

        timeout = self._settings.sandbox_timeout_seconds
        if timeout_seconds is not None:
            timeout = max(1, min(timeout_seconds, self._settings.sandbox_timeout_seconds))

        image = self._image
        try:
            self._client.images.get(image)
        except ImageNotFound as exc:
            raise SandboxImageMissing(
                f"Sandbox image '{image}' is missing. Build it with: "
                f"docker build -t {image} backend/tests/fixtures/images/<ecosystem>"
            ) from exc

        archive = _workspace_archive(workspace_path, include_node_modules=include_node_modules)
        sandbox_labels = {"verifix.sandbox": "true", **dict(labels or {})}
        container: Any | None = None
        started_at = time.monotonic()

        try:
            container = self._client.containers.create(
                image,
                command=list(command),
                working_dir=_SANDBOX_WORKDIR,
                network_mode="none",
                mem_limit=self._settings.sandbox_mem_limit,
                nano_cpus=self._settings.sandbox_nano_cpus,
                read_only=False,
                pids_limit=self._settings.sandbox_pids_limit,
                cap_drop=["ALL"],
                security_opt=["no-new-privileges:true"],
                tmpfs={"/tmp": "rw,size=64m,exec"},
                environment=dict(SAFE_RUNTIME_ENV),
                labels=sandbox_labels,
            )
            if not container.put_archive(_SANDBOX_WORKDIR, archive):
                raise SandboxError("Failed to copy workspace into the sandbox container")

            container.start()
            timed_out = False
            exit_code: int | None = None
            executor = ThreadPoolExecutor(max_workers=1)
            wait_future = executor.submit(container.wait)
            try:
                wait_result = wait_future.result(timeout=timeout)
                exit_code = int(wait_result.get("StatusCode", -1))
            except FuturesTimeoutError:
                timed_out = True
                try:
                    container.kill()
                except DockerException as exc:
                    logger.warning("Failed to kill timed-out sandbox container: %s", exc)
                try:
                    wait_result = wait_future.result(timeout=5)
                    exit_code = int(wait_result.get("StatusCode", -1))
                except Exception:  # noqa: BLE001 - kill already attempted
                    exit_code = None
            finally:
                executor.shutdown(wait=False, cancel_futures=True)

            stdout = _decode_and_scrub(
                container.logs(stdout=True, stderr=False),
                self._settings.sandbox_max_output_chars,
            )
            stderr = _decode_and_scrub(
                container.logs(stdout=False, stderr=True),
                self._settings.sandbox_max_output_chars,
            )
            return SandboxResult(
                exit_code=exit_code,
                stdout=stdout,
                stderr=stderr,
                timed_out=timed_out,
                duration_seconds=round(time.monotonic() - started_at, 3),
                container_id=str(container.id),
                artifacts=_read_artifacts(
                    container, artifact_paths, self._settings.sandbox_max_output_chars
                ),
            )
        finally:
            if container is not None:
                try:
                    container.remove(force=True)
                except DockerException as exc:
                    logger.warning(
                        "Failed to remove sandbox container %s: %s",
                        getattr(container, "id", "unknown"),
                        exc,
                    )


async def run_in_sandbox(
    image_tag: str,
    workspace_dir: Path,
    command: str,
    memory_limit_mb: int = 512,
    timeout_seconds: int = 30,
    *,
    client: Any | None = None,
    include_node_modules: bool = False,
    labels: Mapping[str, str] | None = None,
    pids_limit: int = 256,
    max_output_chars: int = 200_000,
    max_timeout_seconds: int | None = None,
    artifact_paths: Sequence[str] = (),
) -> SandboxResult:
    """Run one command in an ephemeral, offline, non-root container per call."""
    return await asyncio.to_thread(
        _run_in_sandbox_sync,
        image_tag,
        workspace_dir,
        command,
        memory_limit_mb,
        timeout_seconds,
        client,
        include_node_modules,
        dict(labels or {}),
        pids_limit,
        max_output_chars,
        max_timeout_seconds,
        tuple(artifact_paths),
    )


def _run_in_sandbox_sync(
    image_tag: str,
    workspace_dir: Path,
    command: str,
    memory_limit_mb: int,
    timeout_seconds: int,
    injected_client: Any | None,
    include_node_modules: bool,
    labels: dict[str, str],
    pids_limit: int,
    max_output_chars: int,
    max_timeout_seconds: int | None,
    artifact_paths: tuple[str, ...] = (),
) -> SandboxResult:
    workspace_path = Path(workspace_dir).resolve()
    if not workspace_path.is_dir():
        raise SandboxError(f"Sandbox workspace is not a directory: {workspace_path}")
    if not command.strip():
        raise SandboxError("Sandbox command must not be empty")

    owns_client = injected_client is None
    client: Any = injected_client or docker.from_env()
    container: Any | None = None
    started_at = time.monotonic()
    timeout = max(1, int(timeout_seconds))
    if max_timeout_seconds is not None:
        timeout = min(timeout, max(1, int(max_timeout_seconds)))
    sandbox_labels = {"verifix.sandbox": "true", **labels}

    try:
        container = client.containers.create(
            image_tag,
            command=["sh", "-c", command],
            network_mode="none",
            user="verifix",
            working_dir=_SANDBOX_WORKDIR,
            mem_limit=f"{memory_limit_mb}m",
            nano_cpus=1_000_000_000,
            read_only=False,
            pids_limit=pids_limit,
            cap_drop=["ALL"],
            security_opt=["no-new-privileges:true"],
            tmpfs={"/tmp": "rw,size=64m,exec"},
            environment=dict(SAFE_RUNTIME_ENV),
            labels=sandbox_labels,
        )
        archive = _workspace_archive(workspace_path, include_node_modules=include_node_modules)
        if not container.put_archive(_SANDBOX_WORKDIR, archive):
            raise SandboxError("Failed to copy workspace into the sandbox container")

        container.start()
        timed_out = False
        exit_code: int | None = None
        executor = ThreadPoolExecutor(max_workers=1)
        wait_future = executor.submit(container.wait)
        try:
            wait_result = wait_future.result(timeout=timeout)
            exit_code = int(wait_result.get("StatusCode", -1))
        except FuturesTimeoutError:
            timed_out = True
            try:
                container.kill()
            except DockerException as exc:
                logger.warning("Failed to kill timed-out sandbox container: %s", exc)
            try:
                wait_result = wait_future.result(timeout=5)
                exit_code = int(wait_result.get("StatusCode", -1))
            except Exception:  # noqa: BLE001 - kill already attempted
                exit_code = None
        finally:
            executor.shutdown(wait=False, cancel_futures=True)

        stdout = _decode_and_scrub(
            container.logs(stdout=True, stderr=False),
            max_output_chars,
        )
        stderr = _decode_and_scrub(
            container.logs(stdout=False, stderr=True),
            max_output_chars,
        )
        return SandboxResult(
            exit_code=exit_code,
            stdout=stdout,
            stderr=stderr,
            timed_out=timed_out,
            duration_seconds=round(time.monotonic() - started_at, 3),
            container_id=str(container.id),
            artifacts=_read_artifacts(container, artifact_paths, max_output_chars),
        )
    finally:
        if container is not None:
            try:
                container.remove(force=True)
            except DockerException as exc:
                logger.warning(
                    "Failed to remove sandbox container %s: %s",
                    getattr(container, "id", "unknown"),
                    exc,
                )
        if owns_client:
            try:
                client.close()
            except DockerException as exc:
                logger.warning("Failed to close sandbox Docker client: %s", exc)


def _decode_and_scrub(raw: Any, max_chars: int) -> str:
    data = raw if isinstance(raw, bytes) else b""
    return scrub_text(data.decode("utf-8", errors="replace"))[:max_chars]
