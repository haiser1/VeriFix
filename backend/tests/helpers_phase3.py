from __future__ import annotations

import subprocess
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any, TypeVar

from pydantic import BaseModel

from app.config import Settings
from app.core.config_resolver import ResolvedProjectConfig
from app.orchestrator.state import TraceEvent
from app.sandbox.runner import SandboxResult

T = TypeVar("T", bound=BaseModel)


class FakeLLM:
    def __init__(self, responses: Sequence[BaseModel | Exception]) -> None:
        self._responses = list(responses)
        self.calls: list[dict[str, Any]] = []

    async def complete_json(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        response_model: type[T],
    ) -> T:
        self.calls.append(
            {
                "system_prompt": system_prompt,
                "user_prompt": user_prompt,
                "response_model": response_model.__name__,
            }
        )
        if not self._responses:
            raise AssertionError("FakeLLM ran out of scripted responses")
        item = self._responses.pop(0)
        if isinstance(item, Exception):
            raise item
        if isinstance(item, response_model):
            return item
        return response_model.model_validate(item.model_dump())

    async def aclose(self) -> None:
        return None


class RecordingPublisher:
    def __init__(self) -> None:
        self.events: list[TraceEvent] = []

    async def emit(self, event: TraceEvent) -> None:
        self.events.append(event)


class FakeSandbox:
    def __init__(self, responses: Sequence[SandboxResult]) -> None:
        self._responses = list(responses)
        self.calls: list[dict[str, Any]] = []

    async def run(
        self,
        workspace: str,
        command: list[str],
        timeout_seconds: int | None = None,
        labels: dict[str, str] | None = None,
        include_node_modules: bool = False,
        artifact_paths: Sequence[str] = (),
    ) -> SandboxResult:
        self.calls.append(
            {
                "workspace": workspace,
                "command": list(command),
                "timeout_seconds": timeout_seconds,
                "labels": dict(labels or {}),
                "include_node_modules": include_node_modules,
                "artifact_paths": list(artifact_paths),
            }
        )
        if not self._responses:
            raise AssertionError("FakeSandbox ran out of scripted results")
        return self._responses.pop(0)


def sandbox_result(
    exit_code: int | None,
    stdout: str = "",
    stderr: str = "",
    *,
    timed_out: bool = False,
    artifacts: dict[str, str] | None = None,
) -> SandboxResult:
    return SandboxResult(
        exit_code=exit_code,
        stdout=stdout,
        stderr=stderr,
        timed_out=timed_out,
        duration_seconds=0.1,
        container_id="fake-container",
        artifacts=dict(artifacts or {}),
    )


def fake_config(**overrides: Any) -> ResolvedProjectConfig:
    values: dict[str, Any] = {
        "repo_url": "acme/widgets",
        "default_branch": "main",
        "github_token": "test-token",
        "observability_provider": "sentry",
        "llm_provider": "openai",
        "llm_model": "test-model",
        "llm_api_key": "test-key",
    }
    values.update(overrides)
    return ResolvedProjectConfig(**values)


def phase3_settings(tmp_path: Path, **overrides: Any) -> Settings:
    values: dict[str, Any] = {
        "workspace_root": str(tmp_path),
        "allowed_git_hosts": "github.com",
        "allow_local_repos": True,
        "git_timeout_seconds": 60,
        "agent_max_tool_chars": 8_000,
    }
    values.update(overrides)
    return Settings(**values)


def git(repo: Path, *args: str) -> str:
    result = subprocess.run(
        ["git", *args],
        cwd=repo,
        check=True,
        capture_output=True,
        text=True,
    )
    return result.stdout


def make_repo(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    git(repo, "init", "-q")
    git(repo, "config", "user.email", "test@example.com")
    git(repo, "config", "user.name", "Test User")
    (repo / "app").mkdir()
    (repo / "tests").mkdir()
    (repo / "app" / "__init__.py").write_text("", encoding="utf-8")
    (repo / "app" / "orders.py").write_text(
        'def create_order(promo):\n    code = promo["code"]\n    return {"promo_code": code}\n',
        encoding="utf-8",
    )
    (repo / "tests" / "test_orders.py").write_text(
        "from app.orders import create_order\n"
        "\n"
        "def test_create_order():\n"
        '    assert create_order({"code": "SAVE10"})["promo_code"] == "SAVE10"\n',
        encoding="utf-8",
    )
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "initial")
    return repo


def diff_for(repo: Path, changes: Mapping[str, str]) -> str:
    for name, content in changes.items():
        (repo / name).write_text(content, encoding="utf-8")
    diff = git(repo, "diff", "--")
    git(repo, "checkout", "--", ".")
    return diff
