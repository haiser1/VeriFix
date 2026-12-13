"""Non-blocking deterministic sandbox image builds with per-hash locking."""

from __future__ import annotations

import asyncio
import io
import logging
from pathlib import Path
from typing import Any

import docker
from docker.errors import DockerException, ImageNotFound

from app.core.config_resolver import ResolvedSandboxConfig
from app.sandbox.dockerfile_gen import (
    compute_config_hash,
    image_tag_for,
    render_dockerfile,
)
from app.sandbox.ecosystems import get_ecosystem_spec

logger = logging.getLogger(__name__)

_BUILD_LOCKS: dict[str, asyncio.Lock] = {}

_MANIFEST_ECOSYSTEMS: tuple[tuple[tuple[str, ...], str], ...] = (
    (("pyproject.toml", "requirements.txt"), "python"),
    (("package.json",), "node"),
    (("go.mod",), "go"),
)


class SandboxBuildError(RuntimeError):
    """Raised when a sandbox image cannot be built."""


def detect_ecosystem(repo_dir: str | Path) -> str | None:
    """Return the first supported ecosystem manifest found at the repo root."""
    root = Path(repo_dir)
    for manifests, ecosystem in _MANIFEST_ECOSYSTEMS:
        if any((root / manifest).is_file() for manifest in manifests):
            return ecosystem
    return None


def _lock_for(config_hash: str) -> asyncio.Lock:
    lock = _BUILD_LOCKS.get(config_hash)
    if lock is None:
        lock = asyncio.Lock()
        _BUILD_LOCKS[config_hash] = lock
    return lock


class SandboxImageBuilder:
    """Build/retrieve one deterministic image tag at a time per config hash."""

    def __init__(self, client: Any | None = None) -> None:
        self._owns_client = client is None
        self._client: Any = client or docker.from_env()

    def close(self) -> None:
        if not self._owns_client:
            return
        try:
            self._client.close()
        except DockerException as exc:
            logger.warning("Failed to close sandbox Docker client: %s", exc)

    async def build(
        self,
        ecosystem: str,
        config_hash: str,
        dockerfile: str,
        *,
        force: bool = False,
    ) -> str:
        image_tag = image_tag_for(ecosystem, config_hash)
        if not force and await asyncio.to_thread(self._image_exists, image_tag):
            return image_tag

        async with _lock_for(config_hash):
            if not force and await asyncio.to_thread(self._image_exists, image_tag):
                return image_tag
            await asyncio.to_thread(self._build_sync, image_tag, dockerfile)
        return image_tag

    async def detect_and_build_for_repo(
        self,
        repo_dir: str | Path,
        config: ResolvedSandboxConfig,
    ) -> str:
        """Resolve a configured profile or auto-detect/build a default image."""
        if not config.auto_detect:
            if config.ecosystem is None or config.base_image is None:
                raise SandboxBuildError("Configured sandbox profile is incomplete")
            config_hash = compute_config_hash(
                config.ecosystem,
                config.base_image,
                config.system_packages,
                config.language_packages,
            )
            dockerfile = render_dockerfile(
                config.ecosystem,
                config.base_image,
                config.system_packages,
                config.language_packages,
            )
            return await self.build(config.ecosystem, config_hash, dockerfile)

        ecosystem = detect_ecosystem(repo_dir)
        if ecosystem is None:
            raise SandboxBuildError(
                "No supported manifest (pyproject.toml, requirements.txt, "
                "package.json, or go.mod) found for sandbox auto-detection"
            )
        spec = get_ecosystem_spec(ecosystem)
        language_packages = list(spec.default_language_packages)
        config_hash = compute_config_hash(
            ecosystem,
            spec.default_base_image,
            [],
            language_packages,
        )
        dockerfile = render_dockerfile(
            ecosystem,
            spec.default_base_image,
            [],
            language_packages,
        )
        return await self.build(ecosystem, config_hash, dockerfile)

    def _image_exists(self, image_tag: str) -> bool:
        try:
            self._client.images.get(image_tag)
        except ImageNotFound:
            return False
        return True

    def _build_sync(self, image_tag: str, dockerfile: str) -> None:
        try:
            self._client.images.build(
                fileobj=io.BytesIO(dockerfile.encode("utf-8")),
                tag=image_tag,
                rm=True,
                forcerm=True,
            )
        except DockerException as exc:
            raise SandboxBuildError(f"Sandbox image build failed: {exc}") from exc
