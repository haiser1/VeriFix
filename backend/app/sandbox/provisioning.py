"""Create and refresh repo-aware sandbox profiles for hub projects."""

from __future__ import annotations

import logging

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
    analyzer = GitHubRepoAnalyzer(config)
    try:
        return await analyzer.analyze(project.repo_url, ref)
    finally:
        await analyzer.aclose()


def profile_from_analysis(analysis: RepoAnalysis) -> SandboxProfile:
    """Build an unsaved auto-repo sandbox profile from a repository analysis."""
    return SandboxProfile(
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
    """Ensure the project has a current auto-repo sandbox profile."""
    analysis = await analyze_project_repo(project, config, ref)
    profile = project.sandbox_profile
    if profile is None or profile.generation_mode != "auto_repo":
        profile = profile_from_analysis(analysis)
        db.add(profile)
        await db.flush()
        project.sandbox_profile_id = profile.id
        await db.commit()
        await db.refresh(project)
        return profile

    if analysis.manifest_hash != profile.manifest_hash:
        profile.name = analysis.project_slug.replace("/", "-")
        profile.ecosystem = analysis.ecosystem
        profile.base_image = analysis.base_image
        profile.package_manager = analysis.package_manager
        profile.system_packages = list(analysis.system_packages)
        profile.language_packages = list(analysis.language_packages)
        profile.manifest_files = dict(analysis.manifest_files)
        profile.default_test_command = analysis.default_test_command
        profile.manifest_hash = analysis.manifest_hash
        profile.build_status = "pending"
        await db.commit()
    return profile
