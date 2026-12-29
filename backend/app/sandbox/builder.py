"""Non-blocking deterministic sandbox image builds, retention, and cleanup."""

from __future__ import annotations

import asyncio
import io
import logging
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import docker
from docker.errors import APIError, DockerException, ImageNotFound
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config_resolver import ResolvedSandboxConfig
from app.models import SandboxProfile
from app.sandbox.dockerfile_gen import (
    build_context_archive,
    compute_config_hash,
    compute_image_hash,
    image_tag_for,
    render_dependency_layer,
    render_dockerfile,
    render_profile_dockerfile,
)
from app.sandbox.ecosystems import STABLE_BASE_IMAGES, get_ecosystem_spec
from app.sandbox.project_dependencies import build_project_dependency_plan
from app.sandbox.repo_analyzer import (
    RepoAnalysis,
    compute_manifest_hash,
    compute_profile_image_hash,
    image_tag_for_project,
)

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


def _bytes_context_archive(dockerfile: str, files: Mapping[str, bytes]) -> io.BytesIO:
    return build_context_archive(
        dockerfile,
        {name: data.decode("utf-8", errors="replace") for name, data in files.items()},
    )


class SandboxImageBuilder:
    """Build/retrieve sandbox images and keep the local Docker disk bounded."""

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
        context_files: Mapping[str, bytes] | None = None,
        force: bool = False,
        labels: Mapping[str, str] | None = None,
    ) -> str:
        image_tag = image_tag_for(ecosystem, config_hash)
        if not force and await asyncio.to_thread(self._image_exists, image_tag):
            return image_tag

        async with _lock_for(config_hash):
            if not force and await asyncio.to_thread(self._image_exists, image_tag):
                return image_tag
            await asyncio.to_thread(
                self._build_sync,
                image_tag,
                dockerfile,
                context_files,
                dict(labels or {}),
            )
        return image_tag

    async def build_from_profile(
        self,
        db: AsyncSession,
        profile: SandboxProfile,
        project_slug: str | None = None,
    ) -> str:
        """Build the image for one repo-aware profile and persist its state."""
        old_tag = profile.cached_image_tag
        dockerfile = render_profile_dockerfile(
            profile.ecosystem,
            profile.base_image,
            profile.package_manager,
            list(profile.system_packages or []),
            list(profile.language_packages or []),
            dict(profile.manifest_files or {}),
        )
        slug = project_slug or profile.name
        image_hash = compute_profile_image_hash(
            profile.ecosystem,
            profile.base_image,
            profile.package_manager,
            list(profile.system_packages or []),
            dict(profile.manifest_files or {}),
            dockerfile,
        )
        tag = image_tag_for_project(slug, image_hash)
        labels = {
            "managed_by": "verifix",
            "verifix.profile_id": str(profile.id),
            "verifix.ecosystem": profile.ecosystem,
            "verifix.manifest_hash": profile.manifest_hash,
        }
        # Release the pooled connection before the build. A Docker build takes
        # minutes, and SQLAlchemy holds a database connection for as long as a
        # transaction is open, so building inside an open transaction would tie
        # up a connection for the whole build. The session keeps the loaded
        # attributes (expire_on_commit is off), so the build still sees them.
        await db.commit()
        try:
            await self._build_tag(tag, dockerfile, dict(profile.manifest_files or {}), labels)
        except SandboxBuildError:
            fallback = self._fallback_base_image(profile.ecosystem)
            if fallback is None or fallback == profile.base_image:
                raise
            logger.warning(
                "sandbox.build_fallback",
                extra={
                    "event": "sandbox.build_fallback",
                    "ecosystem": profile.ecosystem,
                    "from_image": profile.base_image,
                    "to_image": fallback,
                },
            )
            profile.base_image = fallback
            profile.manifest_hash = _recompute_manifest_hash(profile)
            dockerfile = render_profile_dockerfile(
                profile.ecosystem,
                profile.base_image,
                profile.package_manager,
                list(profile.system_packages or []),
                list(profile.language_packages or []),
                dict(profile.manifest_files or {}),
            )
            image_hash = compute_profile_image_hash(
                profile.ecosystem,
                profile.base_image,
                profile.package_manager,
                list(profile.system_packages or []),
                dict(profile.manifest_files or {}),
                dockerfile,
            )
            tag = image_tag_for_project(slug, image_hash)
            await self._build_tag(tag, dockerfile, dict(profile.manifest_files or {}), labels)

        profile.cached_image_tag = tag
        profile.build_status = "ready"
        profile.build_error = None
        await db.commit()
        if old_tag and old_tag != tag:
            await self.remove_image_if_unused(db, old_tag, exclude_profile_id=profile.id)
            await self.cleanup_stale_images(db)
        return tag

    async def _build_tag(
        self,
        tag: str,
        dockerfile: str,
        manifest_files: Mapping[str, str],
        labels: Mapping[str, str],
    ) -> None:
        if await asyncio.to_thread(self._image_exists, tag):
            return
        async with _lock_for(tag):
            if await asyncio.to_thread(self._image_exists, tag):
                return
            await asyncio.to_thread(
                self._build_profile_sync,
                tag,
                dockerfile,
                dict(manifest_files),
                dict(labels),
            )

    def _build_profile_sync(
        self,
        tag: str,
        dockerfile: str,
        manifest_files: dict[str, str],
        labels: dict[str, str],
    ) -> None:
        try:
            self._client.images.build(
                fileobj=build_context_archive(dockerfile, manifest_files),
                custom_context=True,
                tag=tag,
                rm=True,
                forcerm=True,
                labels=labels,
            )
        except DockerException as exc:
            raise SandboxBuildError(f"Sandbox image build failed: {exc}") from exc

    def _fallback_base_image(self, ecosystem: str) -> str | None:
        fallback: str | None = STABLE_BASE_IMAGES.get(ecosystem)  # type: ignore[call-overload]
        return fallback
    async def remove_image_if_unused(
        self,
        db: AsyncSession,
        image_tag: str,
        exclude_profile_id: Any | None = None,
    ) -> bool:
        """Remove one managed image when no other profile still references it."""
        query = select(SandboxProfile.id).where(SandboxProfile.cached_image_tag == image_tag)
        if exclude_profile_id is not None:
            query = query.where(SandboxProfile.id != exclude_profile_id)
        others = await db.execute(query)
        in_use = others.first() is not None
        # Release the pooled connection before Docker I/O.
        await db.commit()
        if in_use:
            return False
        return await asyncio.to_thread(self._remove_image_sync, image_tag)

    def _remove_image_sync(self, image_tag: str) -> bool:
        try:
            self._client.images.remove(image=image_tag, force=False)
            return True
        except ImageNotFound:
            return False
        except APIError as exc:
            logger.warning(
                "sandbox.image_remove_skipped",
                extra={
                    "event": "sandbox.image_remove_skipped",
                    "image_tag": image_tag,
                    "error": str(exc)[:500],
                },
            )
            return False
        except DockerException as exc:
            logger.warning(
                "sandbox.image_remove_failed",
                extra={
                    "event": "sandbox.image_remove_failed",
                    "image_tag": image_tag,
                    "error": str(exc)[:500],
                },
            )
            return False

    def _remove_managed_image_sync(self, image: Any) -> bool:
        tags = list(getattr(image, "tags", None) or [])
        reference = tags[0] if tags else str(getattr(image, "id", "") or "")
        if not reference:
            return False
        try:
            self._client.images.remove(image=reference, force=False)
            return True
        except (ImageNotFound, APIError, DockerException) as exc:
            logger.warning(
                "sandbox.image_remove_skipped",
                extra={
                    "event": "sandbox.image_remove_skipped",
                    "image_tag": reference,
                    "error": str(exc)[:500],
                },
            )
            return False

    async def cleanup_stale_images(self, db: AsyncSession) -> dict[str, int]:
        """Remove unreferenced managed images and prune dangling layers."""
        result = await db.execute(select(SandboxProfile.cached_image_tag))
        active_tags = {tag for (tag,) in result.all() if tag}
        # Release the pooled connection before Docker I/O.
        await db.commit()
        reclaimed = 0
        removed = 0
        try:
            await asyncio.to_thread(self._prune_dangling)
        except DockerException as exc:
            logger.warning(
                "sandbox.prune_failed",
                extra={"event": "sandbox.prune_failed", "error": str(exc)[:500]},
            )
        images = await asyncio.to_thread(self._managed_images)
        for image in images:
            tags = list(getattr(image, "tags", None) or [])
            if not tags or all(tag not in active_tags for tag in tags):
                size = int(getattr(image, "size", 0) or 0)
                if await asyncio.to_thread(self._remove_managed_image_sync, image):
                    removed += 1
                    reclaimed += size
        return {"removed_images": removed, "reclaimed_bytes": reclaimed}

    def _prune_dangling(self) -> None:
        self._client.images.prune(filters={"dangling": True})

    def _managed_images(self) -> list[Any]:
        return list(
            self._client.images.list(filters={"label": "managed_by=verifix"}) or []
        )

    async def ensure_project_sandbox_ready(
        self,
        db: AsyncSession,
        project: Any,
        ref: str = "HEAD",
        settings: Any | None = None,
    ) -> str | None:
        """Refresh and build the project's auto-repo profile when manifests changed."""
        profile = getattr(project, "sandbox_profile", None)
        if not getattr(project, "repo_url", None):
            return profile.cached_image_tag if profile is not None else None
        if profile is None or not profile.is_repo_detected:
            return profile.cached_image_tag if profile is not None else None
        # Release the pooled connection before the GitHub calls: a session keeps
        # its connection for as long as a transaction is open.
        await db.commit()
        analysis = await self._analyze_project(db, project, ref, settings)
        slug = analysis.project_slug.replace("/", "-")
        if analysis.manifest_hash != profile.manifest_hash or slug != profile.name:
            profile.name = slug
            profile.ecosystem = analysis.ecosystem
            profile.base_image = analysis.base_image
            profile.package_manager = analysis.package_manager
            profile.system_packages = list(analysis.system_packages)
            profile.language_packages = list(analysis.language_packages)
            profile.manifest_files = dict(analysis.manifest_files)
            profile.default_test_command = analysis.default_test_command
            profile.manifest_hash = analysis.manifest_hash
            profile.build_status = "pending"
            profile.build_error = None
            profile.cached_image_tag = None
            await db.commit()
        if profile.build_status != "ready" or not profile.cached_image_tag:
            return await self.build_from_profile(db, profile, analysis.project_slug)
        cached: str | None = profile.cached_image_tag
        return cached

    async def _analyze_project(
        self,
        db: AsyncSession,
        project: Any,
        ref: str,
        settings: Any | None = None,
    ) -> RepoAnalysis:
        from app.core.config_resolver import resolve_project_config
        from app.sandbox.repo_analyzer import GitHubRepoAnalyzer

        config = await resolve_project_config(
            db,
            repo_url=project.repo_url,
            settings=settings,
            workspace_id=getattr(project, "workspace_id", None),
        )
        # Release the pooled connection before the GitHub API calls.
        await db.commit()
        analyzer = GitHubRepoAnalyzer(config)
        try:
            return await analyzer.analyze(project.repo_url, ref)
        finally:
            await analyzer.aclose()

    async def detect_and_build_for_repo(
        self,
        repo_dir: str | Path,
        config: ResolvedSandboxConfig,
    ) -> str:
        """Resolve a configured profile or auto-detect/build a project image."""
        ecosystem, base_image, system_packages, language_packages = self._resolve_profile(
            repo_dir, config
        )
        plan = build_project_dependency_plan(repo_dir, ecosystem)
        cached_tag = config.cached_image_tag
        cached_exists = (
            await asyncio.to_thread(self._image_exists, cached_tag)
            if cached_tag is not None
            else False
        )

        if cached_exists and cached_tag is not None:
            if plan is None:
                return cached_tag
            dockerfile = render_dependency_layer(cached_tag, plan)
            config_hash = compute_image_hash(dockerfile, plan.fingerprint)
            return await self.build(
                ecosystem,
                config_hash,
                dockerfile,
                context_files=plan.files,
            )

        dockerfile = render_dockerfile(
            ecosystem,
            base_image,
            system_packages,
            language_packages,
            dependency_plan=plan,
        )
        config_hash = (
            compute_image_hash(dockerfile, plan.fingerprint)
            if plan is not None
            else compute_config_hash(
                ecosystem,
                base_image,
                system_packages,
                language_packages,
            )
        )
        return await self.build(
            ecosystem,
            config_hash,
            dockerfile,
            context_files=plan.files if plan is not None else None,
        )

    def _resolve_profile(
        self,
        repo_dir: str | Path,
        config: ResolvedSandboxConfig,
    ) -> tuple[str, str, list[str], list[str]]:
        if not config.auto_detect:
            if config.ecosystem is None or config.base_image is None:
                raise SandboxBuildError("Configured sandbox profile is incomplete")
            return (
                config.ecosystem,
                config.base_image,
                list(config.system_packages),
                list(config.language_packages),
            )

        ecosystem = detect_ecosystem(repo_dir)
        if ecosystem is None:
            raise SandboxBuildError(
                "No supported manifest (pyproject.toml, requirements.txt, "
                "package.json, or go.mod) found for sandbox auto-detection"
            )
        spec = get_ecosystem_spec(ecosystem)
        return (
            ecosystem,
            spec.default_base_image,
            [],
            list(spec.default_language_packages),
        )

    def _image_exists(self, image_tag: str) -> bool:
        try:
            self._client.images.get(image_tag)
        except ImageNotFound:
            return False
        return True

    def _build_sync(
        self,
        image_tag: str,
        dockerfile: str,
        context_files: Mapping[str, bytes] | None,
        labels: Mapping[str, str] | None = None,
    ) -> None:
        try:
            if context_files:
                self._client.images.build(
                    fileobj=_bytes_context_archive(dockerfile, context_files),
                    custom_context=True,
                    tag=image_tag,
                    rm=True,
                    forcerm=True,
                    labels=dict(labels or {}),
                )
                return
            self._client.images.build(
                fileobj=io.BytesIO(dockerfile.encode("utf-8")),
                tag=image_tag,
                rm=True,
                forcerm=True,
                labels=dict(labels or {}),
            )
        except DockerException as exc:
            raise SandboxBuildError(f"Sandbox image build failed: {exc}") from exc


def _recompute_manifest_hash(profile: SandboxProfile) -> str:
    return compute_manifest_hash(
        profile.ecosystem,
        profile.base_image,
        profile.package_manager,
        list(profile.system_packages or []),
        dict(profile.manifest_files or {}),
    )
