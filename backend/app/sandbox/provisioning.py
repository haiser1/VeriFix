"""Create and refresh repo-aware sandbox profiles for hub projects."""

from __future__ import annotations

import logging
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config_resolver import ResolvedProjectConfig
from app.models import Project, SandboxProfile
from app.sandbox.repo_analyzer import GitHubRepoAnalyzer, RepoAnalysis

logger = logging.getLogger(__name__)


async def analyze_project_repo(
    project: Project,
    config: ResolvedProjectConfig,
    ref: str = "HEAD",
) -> RepoAnalysis:
    """Resolve the repo's runtime, package manager, and manifests."""
    if not project.repo_url:
        raise ValueError("Project has no repository URL")
    analyzer = GitHubRepoAnalyzer(config)
    try:
        return await analyzer.analyze(project.repo_url, ref)
    finally:
        await analyzer.aclose()


def profile_from_analysis(
    analysis: RepoAnalysis, *, workspace_id: UUID | None = None
) -> SandboxProfile:
    """Build an unsaved auto-repo sandbox profile from a repository analysis."""
    return SandboxProfile(
        workspace_id=workspace_id,
        name=analysis.project_slug.replace("/", "-"),
        generation_mode="auto_repo",
        ecosystem=analysis.ecosystem,
        base_image=analysis.base_image,
        package_manager=analysis.package_manager,
        system_packages=list(analysis.system_packages),
        language_packages=list(analysis.language_packages),
        manifest_files=dict(analysis.manifest_files),
        default_test_command=analysis.default_test_command,
        memory_limit_mb=512,
        timeout_seconds=30,
        manifest_hash=analysis.manifest_hash,
        build_status="pending",
    )


async def ensure_auto_sandbox_profile(
    db: AsyncSession,
    project: Project,
    config: ResolvedProjectConfig,
    ref: str = "HEAD",
) -> SandboxProfile:
    """Ensure the project has a current auto-repo sandbox profile for its repo."""
    analysis = await analyze_project_repo(project, config, ref)
    profile = (
        await db.get(SandboxProfile, project.sandbox_profile_id)
        if project.sandbox_profile_id is not None
        else None
    )
    if profile is None or not profile.is_repo_detected:
        profile = profile_from_analysis(analysis, workspace_id=project.workspace_id)
        db.add(profile)
        await db.flush()
        project.sandbox_profile_id = profile.id
        await db.commit()
        await db.refresh(project)
        return profile

    # Auto-detected profiles are tenant-owned; claim legacy orphan rows on use.
    if profile.workspace_id != project.workspace_id:
        profile.workspace_id = project.workspace_id
        await db.commit()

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
        # The cached image was built from the previous repo's manifests; drop it
        # so no stale image is used until the new one is built.
        profile.cached_image_tag = None
        await db.commit()
    return profile
