"""Shared agent dependencies and safe state helpers."""

from __future__ import annotations

import shlex
import time
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any, Protocol

from app.agents.llm import LLMClient
from app.config import Settings
from app.core.config_resolver import ResolvedProjectConfig
from app.orchestrator.events import EventPublisher
from app.orchestrator.state import IncidentState, TraceEvent, TraceEventType, make_event
from app.sandbox.runner import SandboxResult
from app.tools.git_ops import GitOps


class AgentError(RuntimeError):
    """Raised when an agent cannot continue safely."""


class SandboxProtocol(Protocol):
    async def run(
        self,
        workspace: str,
        command: list[str],
        timeout_seconds: int | None = None,
        labels: dict[str, str] | None = None,
        include_node_modules: bool = False,
        artifact_paths: Sequence[str] = (),
    ) -> SandboxResult: ...


@dataclass(frozen=True)
class AgentServices:
    settings: Settings
    config: ResolvedProjectConfig
    llm: LLMClient
    publisher: EventPublisher
    git: GitOps
    sandbox: SandboxProtocol
    # Optional per-request Sentry bearer token minted by the worker; the
    # 8-hour app token resolved at run start is reused when absent.
    observability_token_provider: Callable[[], Awaitable[str | None]] | None = None

    def effective_verify_command(self, profile_command: list[str]) -> list[str]:
        if self.config.test_command_override:
            return list(profile_command)
        default = self.config.sandbox.default_test_command
        if not default:
            return list(profile_command)
        try:
            command = shlex.split(default.strip())
        except ValueError:
            return list(profile_command)
        return command or list(profile_command)

    async def emit(
        self,
        state: IncidentState,
        *,
        node: str,
        event_type: TraceEventType,
        message: str,
        attempt: int = 0,
        duration_ms: int | None = None,
        data: dict[str, Any] | None = None,
    ) -> TraceEvent:
        event = make_event(
            incident_id=str(state.get("incident_id", "")),
            run_id=str(state.get("run_id", "")),
            node=node,
            event_type=event_type,
            message=message,
            attempt=attempt,
            duration_ms=duration_ms,
            data=data,
        )
        await self.publisher.emit(event)
        return event


def elapsed_ms(started: float) -> int:
    return max(0, int((time.monotonic() - started) * 1000))


def safe_relative_file(repo: str, value: str) -> str | None:
    path = PurePosixPath(value.replace("\\", "/"))
    if path.is_absolute() or ".." in path.parts or not path.parts:
        return None
    if path.parts[0] in {".git", ".venv", "venv", "node_modules"}:
        return None
    root = Path(repo).resolve()
    try:
        target = (root / path).resolve()
    except OSError:
        return None
    if not target.is_relative_to(root) or not target.is_file():
        return None
    return path.as_posix()
