"""Tests for the repo-aware sandbox profile builder, fallback, and cleanup."""

from __future__ import annotations

import io
import tarfile
from typing import Any

import pytest
from docker.errors import APIError, ImageNotFound

from app.db import SessionFactory
from app.models import SandboxProfile
from app.sandbox.builder import SandboxBuildError, SandboxImageBuilder
from app.sandbox.dockerfile_gen import render_profile_dockerfile
from app.sandbox.repo_analyzer import (
    compute_manifest_hash,
    compute_profile_image_hash,
    image_tag_for_project,
)

MANIFESTS = {"requirements.txt": "flask==3.0.0\nalembic==1.13.2\n"}


class FakeImage:
    def __init__(self, tags: list[str], size: int = 1024) -> None:
        self.tags = tags
        self.size = size
        self.id = tags[0] if tags else "sha256:deadbeef"


class FakeImages:
    def __init__(self) -> None:
        self.existing: set[str] = set()
        self.built: list[dict[str, Any]] = []
        self.removed: list[str] = []
        self.pruned = 0
        self.managed: list[FakeImage] = []
        self.fail_builds: set[str] = set()

    def get(self, image: str) -> object:
        if image in self.existing:
            return object()
        raise ImageNotFound(f"Image {image} not found")

    def build(self, **kwargs: Any) -> tuple[object, list[str]]:
        tag = str(kwargs["tag"])
        if tag in self.fail_builds:
            from docker.errors import BuildError

            raise BuildError("pull access denied", [])
        fileobj = kwargs["fileobj"]
        assert isinstance(fileobj, io.BytesIO)
        dockerfile = ""
        with tarfile.open(fileobj=fileobj, mode="r:") as archive:
            member = archive.extractfile("Dockerfile")
            assert member is not None
            dockerfile = member.read().decode("utf-8")
        self.built.append({"tag": tag, "dockerfile": dockerfile, **kwargs})
        self.existing.add(tag)
        return object(), []

    def remove(self, image: str, force: bool = False) -> None:
        if image in self.existing:
            self.removed.append(image)
            self.existing.discard(image)
            return
        if image.startswith("sha256:"):
            self.removed.append(image)
            return
        raise ImageNotFound(f"Image {image} not found")
    def prune(self, filters: dict[str, Any]) -> Any:
        self.pruned += 1
        return {"ImagesDeleted": [], "SpaceReclaimed": 0}

    def list(self, filters: dict[str, Any]) -> list[FakeImage]:
        return list(self.managed)


class FakeClient:
    def __init__(self) -> None:
        self.images = FakeImages()
        self.closed = False

    def close(self) -> None:
        self.closed = True


def _profile(**overrides: Any) -> SandboxProfile:
    values: dict[str, Any] = {
        "name": "acme-orders",
        "generation_mode": "auto_repo",
        "ecosystem": "python",
        "base_image": "python:3.13-slim",
        "package_manager": "pip",
        "system_packages": ["libpq-dev"],
        "language_packages": ["pytest"],
        "manifest_files": dict(MANIFESTS),
        "default_test_command": "pytest",
        "memory_limit_mb": 512,
        "timeout_seconds": 30,
        "manifest_hash": compute_manifest_hash(
            "python",
            "python:3.13-slim",
            "pip",
            ["libpq-dev"],
            dict(MANIFESTS),
        ),
        "build_status": "pending",
    }
    values.update(overrides)
    return SandboxProfile(**values)


def _expected_tag(profile: SandboxProfile, slug: str = "acme/orders") -> str:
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
    return image_tag_for_project(slug, image_hash)


@pytest.mark.asyncio
async def test_build_from_profile_uses_manifest_context_and_persists_tag(
    session_factory: SessionFactory,
) -> None:
    async with session_factory() as session:
        profile = _profile()
        session.add(profile)
        await session.commit()
        await session.refresh(profile)

        client = FakeClient()
        builder = SandboxImageBuilder(client=client)
        tag = await builder.build_from_profile(session, profile, "acme/orders")

        assert tag == _expected_tag(profile)
        assert profile.cached_image_tag == tag
        assert profile.build_status == "ready"
        assert profile.build_error is None
        build = client.images.built[0]
        assert build["tag"] == tag
        assert "COPY" in build["dockerfile"]
        assert "pip install" in build["dockerfile"]
        assert build["labels"]["managed_by"] == "verifix"
        assert build["labels"]["verifix.manifest_hash"] == profile.manifest_hash
        assert build["labels"]["verifix.ecosystem"] == "python"


@pytest.mark.asyncio
async def test_build_from_profile_falls_back_to_stable_base_image(
    session_factory: SessionFactory,
) -> None:
    async with session_factory() as session:
        profile = _profile(base_image="python:9.99-slim")
        session.add(profile)
        await session.commit()
        await session.refresh(profile)

        client = FakeClient()
        builder = SandboxImageBuilder(client=client)
        first_tag = _expected_tag(profile)
        client.images.fail_builds.add(first_tag)

        tag = await builder.build_from_profile(session, profile, "acme/orders")

        assert profile.base_image == "python:3.12-slim"
        assert tag == _expected_tag(profile)
        assert profile.manifest_hash == compute_manifest_hash(
            "python",
            "python:3.12-slim",
            "pip",
            ["libpq-dev"],
            dict(MANIFESTS),
        )
        assert len(client.images.built) == 1


@pytest.mark.asyncio
async def test_build_from_profile_reraises_when_fallback_is_impossible(
    session_factory: SessionFactory,
) -> None:
    async with session_factory() as session:
        profile = _profile(base_image="python:3.12-slim")
        session.add(profile)
        await session.commit()
        await session.refresh(profile)

        client = FakeClient()
        builder = SandboxImageBuilder(client=client)
        tag = _expected_tag(profile)
        client.images.fail_builds.add(tag)

        with pytest.raises(SandboxBuildError):
            await builder.build_from_profile(session, profile, "acme/orders")


@pytest.mark.asyncio
async def test_remove_image_if_unused_skips_tags_used_by_another_profile(
    session_factory: SessionFactory,
) -> None:
    async with session_factory() as session:
        first = _profile()
        second = _profile(name="other")
        session.add_all([first, second])
        await session.commit()
        await session.refresh(first)
        await session.refresh(second)
        first.cached_image_tag = "verifix-sbx-shared:aaaa"
        second.cached_image_tag = "verifix-sbx-shared:aaaa"
        await session.commit()

        client = FakeClient()
        client.images.existing.add("verifix-sbx-shared:aaaa")
        builder = SandboxImageBuilder(client=client)

        removed = await builder.remove_image_if_unused(
            session, "verifix-sbx-shared:aaaa", exclude_profile_id=first.id
        )

        assert removed is False
        assert client.images.removed == []


@pytest.mark.asyncio
async def test_remove_image_if_unused_removes_unreferenced_tag(
    session_factory: SessionFactory,
) -> None:
    async with session_factory() as session:
        profile = _profile()
        session.add(profile)
        await session.commit()
        await session.refresh(profile)
        profile.cached_image_tag = "verifix-sbx-old:aaaa"
        await session.commit()

        client = FakeClient()
        client.images.existing.add("verifix-sbx-old:aaaa")
        builder = SandboxImageBuilder(client=client)

        removed = await builder.remove_image_if_unused(
            session, "verifix-sbx-old:aaaa", exclude_profile_id=profile.id
        )

        assert removed is True
        assert client.images.removed == ["verifix-sbx-old:aaaa"]


@pytest.mark.asyncio
async def test_remove_image_if_unused_survives_docker_conflicts(
    session_factory: SessionFactory,
) -> None:
    async with session_factory() as session:
        profile = _profile()
        session.add(profile)
        await session.commit()

        client = FakeClient()
        builder = SandboxImageBuilder(client=client)

        def _conflict(image: str, force: bool = False) -> None:
            raise APIError("conflict", response=None)

        client.images.remove = _conflict  # type: ignore[method-assign]

        removed = await builder.remove_image_if_unused(session, "verifix-sbx-x:aaaa")

        assert removed is False


@pytest.mark.asyncio
async def test_cleanup_stale_images_removes_only_unreferenced_managed_images(
    session_factory: SessionFactory,
) -> None:
    async with session_factory() as session:
        profile = _profile()
        session.add(profile)
        await session.commit()
        await session.refresh(profile)
        profile.cached_image_tag = "verifix-sbx-acme-orders:keep"
        await session.commit()

        client = FakeClient()
        client.images.existing.update(
            {"verifix-sbx-acme-orders:keep", "verifix-sbx-acme-orders:stale"}
        )
        client.images.managed = [
            FakeImage(["verifix-sbx-acme-orders:keep"], size=2048),
            FakeImage(["verifix-sbx-acme-orders:stale"], size=4096),
            FakeImage([], size=8192),
        ]
        builder = SandboxImageBuilder(client=client)

        result = await builder.cleanup_stale_images(session)

        assert result["removed_images"] == 2
        assert result["reclaimed_bytes"] == 4096 + 8192
        assert client.images.pruned == 1
        assert "verifix-sbx-acme-orders:keep" not in client.images.removed


@pytest.mark.asyncio
async def test_cleanup_stale_images_prunes_dangling_layers(
    session_factory: SessionFactory,
) -> None:
    async with session_factory() as session:
        client = FakeClient()
        builder = SandboxImageBuilder(client=client)

        result = await builder.cleanup_stale_images(session)

        assert result == {"removed_images": 0, "reclaimed_bytes": 0}
        assert client.images.pruned == 1


@pytest.mark.asyncio
async def test_project_creation_auto_provisions_repo_aware_profile(
    client: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.sandbox.repo_analyzer import RepoAnalysis

    analysis = RepoAnalysis(
        ecosystem="python",
        base_image="python:3.13-slim",
        package_manager="pip",
        system_packages=("libpq-dev",),
        language_packages=("pytest",),
        manifest_files=dict(MANIFESTS),
        manifest_hash=compute_manifest_hash(
            "python",
            "python:3.13-slim",
            "pip",
            ["libpq-dev"],
            dict(MANIFESTS),
        ),
        default_test_command="pytest",
        project_slug="acme/orders",
    )

    async def _fake_analyze(*args: Any, **kwargs: Any) -> RepoAnalysis:
        return analysis

    monkeypatch.setattr(
        "app.sandbox.repo_analyzer.GitHubRepoAnalyzer.analyze",
        _fake_analyze,
    )
    docker = FakeClient()
    builder = SandboxImageBuilder(client=docker)
    monkeypatch.setattr("app.api.sandboxes.SandboxImageBuilder", lambda: builder)

    response = await client.post(
        "/api/v1/projects",
        json={"name": "Orders", "repo_url": "https://github.com/acme/orders.git"},
    )

    assert response.status_code == 201
    profile_id = response.json()["sandbox_profile_id"]
    assert profile_id is not None

    profiles = await client.get("/api/v1/sandboxes")
    assert profiles.status_code == 200
    profile = next(item for item in profiles.json() if item["id"] == profile_id)
    assert profile["generation_mode"] == "auto_repo"
    assert profile["ecosystem"] == "python"
    assert profile["base_image"] == "python:3.13-slim"
    assert profile["package_manager"] == "pip"
    assert profile["manifest_files"] == MANIFESTS
    assert profile["manifest_hash"] == analysis.manifest_hash
    assert profile["default_test_command"] == "pytest"
    assert profile["build_status"] == "ready"
    expected_tag = _expected_tag(_profile(), "acme-orders")
    assert profile["cached_image_tag"] == expected_tag
    assert docker.images.built[0]["tag"] == expected_tag
    assert docker.images.built[0]["labels"]["managed_by"] == "verifix"
    assert "COPY" in docker.images.built[0]["dockerfile"]

    build = await client.post(f"/api/v1/sandboxes/{profile_id}/build")
    assert build.status_code == 202


@pytest.mark.asyncio
async def test_project_update_refreshes_repo_aware_profile(
    client: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Editing a project re-detects the repo and rebuilds the sandbox profile."""
    from app.sandbox.repo_analyzer import RepoAnalysis

    analyses = {
        "acme/orders": RepoAnalysis(
            ecosystem="python",
            base_image="python:3.13-slim",
            package_manager="pip",
            system_packages=("libpq-dev",),
            language_packages=("pytest",),
            manifest_files=dict(MANIFESTS),
            manifest_hash=compute_manifest_hash(
                "python",
                "python:3.13-slim",
                "pip",
                ["libpq-dev"],
                dict(MANIFESTS),
            ),
            default_test_command="pytest",
            project_slug="acme/orders",
        ),
        "acme/billing": RepoAnalysis(
            ecosystem="node",
            base_image="node:22-alpine",
            package_manager="npm",
            system_packages=(),
            language_packages=("vitest",),
            manifest_files={"package.json": '{"name": "billing"}'},
            manifest_hash=compute_manifest_hash(
                "node",
                "node:22-alpine",
                "npm",
                [],
                {"package.json": '{"name": "billing"}'},
            ),
            default_test_command="npm test",
            project_slug="acme/billing",
        ),
    }

    async def _fake_analyze(
        self: Any, repo_url: str, ref: str = "HEAD"
    ) -> RepoAnalysis:
        return analyses[repo_url.removeprefix("https://github.com/")]

    monkeypatch.setattr(
        "app.sandbox.repo_analyzer.GitHubRepoAnalyzer.analyze",
        _fake_analyze,
    )
    docker = FakeClient()
    builder = SandboxImageBuilder(client=docker)
    monkeypatch.setattr("app.api.sandboxes.SandboxImageBuilder", lambda: builder)

    created = await client.post(
        "/api/v1/projects",
        json={"name": "Orders", "repo_url": "https://github.com/acme/orders.git"},
    )
    assert created.status_code == 201
    profile_id = created.json()["sandbox_profile_id"]
    assert profile_id is not None

    updated = await client.put(
        f"/api/v1/projects/{created.json()['id']}",
        json={"repo_url": "https://github.com/acme/billing.git"},
    )

    assert updated.status_code == 200
    assert updated.json()["sandbox_profile_id"] == profile_id

    profiles = await client.get("/api/v1/sandboxes")
    profile = next(item for item in profiles.json() if item["id"] == profile_id)
    assert profile["name"] == "acme-billing"
    assert profile["ecosystem"] == "node"
    assert profile["base_image"] == "node:22-alpine"
    assert profile["manifest_files"] == {"package.json": '{"name": "billing"}'}
    assert profile["build_status"] == "ready"
    billing_tag = _expected_tag(
        _profile(
            ecosystem="node",
            base_image="node:22-alpine",
            package_manager="npm",
            system_packages=[],
            language_packages=["vitest"],
            manifest_files={"package.json": '{"name": "billing"}'},
        ),
        "acme-billing",
    )
    assert profile["cached_image_tag"] == billing_tag
    assert docker.images.built[-1]["tag"] == billing_tag


@pytest.mark.asyncio
async def test_project_creation_still_succeeds_when_auto_provisioning_fails(
    client: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.sandbox.repo_analyzer import RepoAnalysisError

    async def _fail(*args: Any, **kwargs: Any) -> RepoAnalysisError:
        raise RepoAnalysisError("no supported manifest")

    monkeypatch.setattr(
        "app.sandbox.repo_analyzer.GitHubRepoAnalyzer.analyze",
        _fail,
    )

    response = await client.post(
        "/api/v1/projects",
        json={"name": "Broken", "repo_url": "https://github.com/acme/broken.git"},
    )

    assert response.status_code == 201
    assert response.json()["sandbox_profile_id"] is None


@pytest.mark.asyncio
async def test_ensure_project_sandbox_ready_uses_async_config_resolution(
    session_factory: SessionFactory,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Regression: resolving the config must not trigger a blocking lazy load."""
    from app.models import Project
    from app.sandbox.repo_analyzer import RepoAnalysis

    async with session_factory() as session:
        profile = _profile()
        project = Project(
            name="orders",
            repo_url="acme/orders",
            sandbox_profile=profile,
        )
        session.add(project)
        await session.commit()
        await session.refresh(project)

        analysis = RepoAnalysis(
            ecosystem="python",
            base_image="python:3.13-slim",
            package_manager="pip",
            system_packages=("libpq-dev",),
            language_packages=("pytest",),
            manifest_files=dict(MANIFESTS),
            manifest_hash=profile.manifest_hash,
            default_test_command="pytest",
            project_slug="acme/orders",
        )

        async def _fake_analyze(*args: Any, **kwargs: Any) -> RepoAnalysis:
            return analysis

        monkeypatch.setattr(
            "app.sandbox.repo_analyzer.GitHubRepoAnalyzer.analyze",
            _fake_analyze,
        )
        client = FakeClient()
        builder = SandboxImageBuilder(client=client)

        tag = await builder.ensure_project_sandbox_ready(session, project)

        assert tag == _expected_tag(profile)
        assert profile.build_status == "ready"
        assert profile.cached_image_tag == tag


@pytest.mark.asyncio
async def test_ensure_project_sandbox_ready_refreshes_changed_manifests(
    session_factory: SessionFactory,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.models import Project
    from app.sandbox.repo_analyzer import RepoAnalysis

    async with session_factory() as session:
        profile = _profile(manifest_hash="b" * 64)
        project = Project(
            name="orders",
            repo_url="acme/orders",
            sandbox_profile=profile,
        )
        session.add(project)
        await session.commit()
        await session.refresh(project)

        analysis = RepoAnalysis(
            ecosystem="python",
            base_image="python:3.13-slim",
            package_manager="pip",
            system_packages=("libpq-dev",),
            language_packages=("pytest",),
            manifest_files=dict(MANIFESTS),
            manifest_hash=profile.manifest_hash,
            default_test_command="pytest",
            project_slug="acme/orders",
        )

        async def _fake_analyze(*args: Any, **kwargs: Any) -> RepoAnalysis:
            return analysis

        monkeypatch.setattr(
            "app.sandbox.repo_analyzer.GitHubRepoAnalyzer.analyze",
            _fake_analyze,
        )
        client = FakeClient()
        builder = SandboxImageBuilder(client=client)

        tag = await builder.ensure_project_sandbox_ready(session, project)

        assert tag == _expected_tag(profile)
        assert profile.build_status == "ready"
        assert profile.cached_image_tag == tag
