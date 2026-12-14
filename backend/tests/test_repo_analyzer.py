"""Tests for repo-aware manifest analysis and dynamic runtime resolution."""

from __future__ import annotations

import base64
import json
from typing import Any

import httpx
import pytest

from app.core.config_resolver import ResolvedProjectConfig, ResolvedVcsConfig
from app.sandbox.repo_analyzer import (
    GitHubRepoAnalyzer,
    RepoAnalysisError,
    compute_manifest_hash,
    image_tag_for_project,
)

OWNER = "acme"
REPO = "orders"


def _config(token: str | None = None) -> ResolvedProjectConfig:
    return ResolvedProjectConfig(
        repo_url=f"{OWNER}/{REPO}",
        vcs=ResolvedVcsConfig(api_url="https://api.github.com", token=token),
    )


def _blob(content: str) -> dict[str, Any]:
    return {
        "encoding": "base64",
        "content": base64.b64encode(content.encode("utf-8")).decode("ascii"),
    }


def _transport(tree: list[str], files: dict[str, str]) -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path.endswith("/git/trees/HEAD"):
            return httpx.Response(
                200,
                json={
                    "tree": [
                        {"path": name, "type": "blob"} for name in sorted(tree)
                    ]
                },
            )
        for name, content in files.items():
            if path.endswith(f"/contents/{name}"):
                return httpx.Response(200, json=_blob(content))
        return httpx.Response(404, json={"message": "Not Found"})

    return httpx.MockTransport(handler)


def _analyzer(
    tree: list[str],
    files: dict[str, str],
    token: str | None = None,
) -> GitHubRepoAnalyzer:
    client = httpx.AsyncClient(
        base_url="https://api.github.com",
        transport=_transport(tree, files),
    )
    return GitHubRepoAnalyzer(_config(token), http_client=client)


@pytest.mark.asyncio
async def test_go_manifest_resolves_toolchain_version_and_modules() -> None:
    analyzer = _analyzer(
        ["go.mod", "go.sum"],
        {
            "go.mod": "module example.com/orders\n\ngo 1.24\n\ntoolchain go1.26.1\n",
            "go.sum": "",
        },
    )
    try:
        analysis = await analyzer.analyze(f"{OWNER}/{REPO}")
    finally:
        await analyzer.aclose()

    assert analysis.ecosystem == "go"
    assert analysis.base_image == "golang:1.26-alpine"
    assert analysis.package_manager == "go"
    assert analysis.default_test_command == "go test -v ./..."
    assert "go.mod" in analysis.manifest_files


@pytest.mark.asyncio
async def test_go_version_file_wins_over_go_mod_directive() -> None:
    analyzer = _analyzer(
        ["go.mod", ".go-version"],
        {"go.mod": "module example.com/orders\n\ngo 1.22\n", ".go-version": "1.25.3\n"},
    )
    try:
        analysis = await analyzer.analyze(f"{OWNER}/{REPO}")
    finally:
        await analyzer.aclose()

    assert analysis.base_image == "golang:1.25-alpine"


@pytest.mark.asyncio
async def test_python_version_resolution_priority_and_package_manager() -> None:
    analyzer = _analyzer(
        ["pyproject.toml", "uv.lock", ".python-version", "requirements.txt"],
        {
            "pyproject.toml": '[project]\nname = "orders"\nrequires-python = ">=3.9"\n',
            "uv.lock": "version = 1\n",
            ".python-version": "3.13.2\n",
            "requirements.txt": "flask==3.0.0\n",
        },
    )
    try:
        analysis = await analyzer.analyze(f"{OWNER}/{REPO}")
    finally:
        await analyzer.aclose()

    assert analysis.ecosystem == "python"
    assert analysis.base_image == "python:3.13-slim"
    assert analysis.package_manager == "uv"
    assert analysis.default_test_command == "pytest"
    assert "pytest" in analysis.language_packages


@pytest.mark.asyncio
async def test_python_requires_python_constraint_resolves_version() -> None:
    analyzer = _analyzer(
        ["pyproject.toml"],
        {"pyproject.toml": '[project]\nname = "orders"\nrequires-python = ">=3.11,<4"\n'},
    )
    try:
        analysis = await analyzer.analyze(f"{OWNER}/{REPO}")
    finally:
        await analyzer.aclose()

    assert analysis.base_image == "python:3.11-slim"
    assert analysis.package_manager == "pip"


@pytest.mark.asyncio
async def test_python_native_dependency_heuristic_adds_apt_packages() -> None:
    analyzer = _analyzer(
        ["requirements.txt"],
        {"requirements.txt": "psycopg[binary]==3.2\ncryptography==43.0\n"},
    )
    try:
        analysis = await analyzer.analyze(f"{OWNER}/{REPO}")
    finally:
        await analyzer.aclose()

    assert "libpq-dev" in analysis.system_packages
    assert "gcc" in analysis.system_packages
    assert "build-essential" in analysis.system_packages
    assert "libssl-dev" in analysis.system_packages


@pytest.mark.asyncio
async def test_node_version_resolution_and_test_command() -> None:
    analyzer = _analyzer(
        ["package.json", ".nvmrc", "pnpm-lock.yaml"],
        {
            "package.json": json.dumps(
                {
                    "name": "web",
                    "engines": {"node": ">=18"},
                    "scripts": {"test": "vitest run"},
                    "dependencies": {"sharp": "0.33.0"},
                }
            ),
            ".nvmrc": "v22.14.0\n",
            "pnpm-lock.yaml": "lockfileVersion: '9.0'\n",
        },
    )
    try:
        analysis = await analyzer.analyze(f"{OWNER}/{REPO}")
    finally:
        await analyzer.aclose()

    assert analysis.ecosystem == "node"
    assert analysis.base_image == "node:22-alpine"
    assert analysis.package_manager == "pnpm"
    assert analysis.default_test_command == "npx vitest run"
    assert "python3" in analysis.system_packages
    assert "g++" in analysis.system_packages


@pytest.mark.asyncio
async def test_analyzer_raises_when_no_supported_manifest_exists() -> None:
    analyzer = _analyzer(["README.md"], {"README.md": "hello"})
    try:
        with pytest.raises(RepoAnalysisError):
            await analyzer.analyze(f"{OWNER}/{REPO}")
    finally:
        await analyzer.aclose()


@pytest.mark.asyncio
async def test_analyzer_sends_bearer_token_when_configured() -> None:
    seen: dict[str, str] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["authorization"] = request.headers.get("authorization", "")
        if request.url.path.endswith("/git/trees/HEAD"):
            return httpx.Response(
                200, json={"tree": [{"path": "go.mod", "type": "blob"}]}
            )
        return httpx.Response(200, json=_blob("module example.com/orders\n\ngo 1.22\n"))

    client = httpx.AsyncClient(
        base_url="https://api.github.com",
        transport=httpx.MockTransport(handler),
    )
    analyzer = GitHubRepoAnalyzer(_config("ghp_secret"), http_client=client)
    try:
        await analyzer.analyze(f"{OWNER}/{REPO}")
    finally:
        await analyzer.aclose()

    assert seen["authorization"] == "Bearer ghp_secret"


@pytest.mark.asyncio
async def test_analyzer_omits_authorization_for_public_repositories() -> None:
    seen: dict[str, str] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["authorization"] = request.headers.get("authorization", "absent")
        if request.url.path.endswith("/git/trees/HEAD"):
            return httpx.Response(
                200, json={"tree": [{"path": "go.mod", "type": "blob"}]}
            )
        return httpx.Response(200, json=_blob("module example.com/orders\n\ngo 1.22\n"))

    client = httpx.AsyncClient(
        base_url="https://api.github.com",
        transport=httpx.MockTransport(handler),
    )
    analyzer = GitHubRepoAnalyzer(_config(), http_client=client)
    try:
        await analyzer.analyze(f"{OWNER}/{REPO}")
    finally:
        await analyzer.aclose()

    assert seen["authorization"] == "absent"


def test_manifest_hash_is_deterministic_and_content_sensitive() -> None:
    first = compute_manifest_hash("python", "python:3.13-slim", "pip", ["gcc"], {"a": "1"})
    same = compute_manifest_hash("python", "python:3.13-slim", "pip", ["gcc"], {"a": "1"})
    changed = compute_manifest_hash("python", "python:3.13-slim", "pip", ["gcc"], {"a": "2"})
    reordered = compute_manifest_hash("python", "python:3.13-slim", "pip", ["gcc"], {"a": "1"})

    assert first == same == reordered
    assert first != changed
    assert len(first) == 64


def test_image_tag_embeds_project_slug_and_hash_prefix() -> None:
    tag = image_tag_for_project("acme/orders", "a" * 64)
    assert tag == "verifix-sbx-acme-orders:aaaaaaaaaaaa"
