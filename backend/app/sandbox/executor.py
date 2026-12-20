"""Execute configured or auto-detected sandbox profiles offline."""

from __future__ import annotations

import shlex
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from docker.errors import ImageNotFound

from app.config import Settings
from app.core.config_resolver import ResolvedSandboxConfig
from app.sandbox.builder import SandboxImageBuilder
from app.sandbox.runner import SandboxResult, run_in_sandbox


class ConfiguredSandboxRunner:
    """Resolve a project sandbox config and run commands through run_in_sandbox."""

    def __init__(
        self,
        settings: Settings,
        config: ResolvedSandboxConfig,
        *,
        builder: Any | None = None,
    ) -> None:
        self._settings = settings
        self._config = config
        self._builder = builder or SandboxImageBuilder()

    def close(self) -> None:
        self._builder.close()

    async def run(
        self,
        workspace: str,
        command: Sequence[str],
        timeout_seconds: int | None = None,
        labels: Mapping[str, str] | None = None,
        include_node_modules: bool = False,
        artifact_paths: Sequence[str] = (),
    ) -> SandboxResult:
        image_tag = await self._resolve_image(workspace)

        requested = timeout_seconds if timeout_seconds is not None else self._config.timeout_seconds
        timeout = max(
            1,
            min(
                requested,
                self._config.timeout_seconds,
                self._settings.sandbox_timeout_seconds,
            ),
        )
        execution_labels = dict(labels or {})
        try:
            return await run_in_sandbox(
                image_tag,
                Path(workspace),
                shlex.join(list(command)),
                self._config.memory_limit_mb,
                timeout,
                include_node_modules=include_node_modules,
                labels=execution_labels,
                pids_limit=self._settings.sandbox_pids_limit,
                max_output_chars=self._settings.sandbox_max_output_chars,
                max_timeout_seconds=self._settings.sandbox_timeout_seconds,
                artifact_paths=artifact_paths,
            )
        except ImageNotFound:
            image_tag = await self._resolve_image(workspace, force_rebuild=True)
            return await run_in_sandbox(
                image_tag,
                Path(workspace),
                shlex.join(list(command)),
                self._config.memory_limit_mb,
                timeout,
                include_node_modules=include_node_modules,
                labels=execution_labels,
                pids_limit=self._settings.sandbox_pids_limit,
                max_output_chars=self._settings.sandbox_max_output_chars,
                max_timeout_seconds=self._settings.sandbox_timeout_seconds,
                artifact_paths=artifact_paths,
            )

    async def _resolve_image(self, workspace: str, force_rebuild: bool = False) -> str:
        """Use the repo-aware profile image when present, else build from the repo."""
        cached_tag = self._config.cached_image_tag
        if (
            not force_rebuild
            and cached_tag
            and self._config.generation_mode == "auto_repo"
            and self._config.manifest_hash
        ):
            return cached_tag
        return await self._builder.detect_and_build_for_repo(workspace, self._config)
