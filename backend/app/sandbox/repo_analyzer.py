"""Repo-aware manifest analysis and dynamic runtime version resolution.

Reads a GitHub repository's file tree and manifest contents over the REST API
(no full clone) to determine the language ecosystem, the runtime version, the
package manager, the native OS packages the project needs, and the test command.

The resolved image tag embeds the project slug so images from different
repositories never collide even when their manifests are identical.
"""

from __future__ import annotations

import hashlib
import json
import re
import tomllib
from dataclasses import dataclass, field
from typing import Any, Literal

import httpx
from tenacity import (
    retry,
    retry_if_exception_type,
    stop_after_attempt,
    wait_exponential,
)

from app.core.config_resolver import ResolvedProjectConfig
from app.core.repo import normalize_repo_slug
from app.sandbox.ecosystems import STABLE_BASE_IMAGES

EcosystemName = Literal["python", "node", "go"]
PackageManager = Literal["pip", "poetry", "uv", "npm", "pnpm", "yarn", "go"]

_RETRYABLE_STATUS = frozenset({429, 500, 502, 503, 504})
_MAX_MANIFEST_BYTES = 512 * 1024
_MAX_MANIFEST_FILES = 40

_PYTHON_MANIFEST_NAMES = frozenset(
    {
        "pyproject.toml",
        "requirements.txt",
        "requirements-dev.txt",
        "poetry.lock",
        "uv.lock",
        ".python-version",
        "runtime.txt",
    }
)
_NODE_MANIFEST_NAMES = frozenset(
    {
        "package.json",
        ".nvmrc",
        ".node-version",
        "package-lock.json",
        "pnpm-lock.yaml",
        "yarn.lock",
    }
)
_GO_MANIFEST_NAMES = frozenset({"go.mod", "go.sum", ".go-version"})

_PYTHON_NATIVE_PACKAGES: tuple[tuple[tuple[str, ...], tuple[str, ...]], ...] = (
    (("psycopg2", "psycopg"), ("libpq-dev", "gcc")),
    (("mysqlclient",), ("default-libmysqlclient-dev", "pkg-config", "gcc")),
    (("cryptography", "bcrypt", "cffi"), ("build-essential", "libffi-dev", "libssl-dev")),
    (("pillow",), ("libjpeg-dev", "zlib1g-dev")),
)
_NODE_NATIVE_PACKAGES: tuple[tuple[tuple[str, ...], tuple[str, ...]], ...] = (
    (("bcrypt", "sharp"), ("python3", "make", "g++")),
)

_SEMVER = re.compile(r"(\d+)(?:\.(\d+))?(?:\.(\d+))?")


class RepoAnalysisError(RuntimeError):
    """Raised when a repository cannot be analyzed for sandbox provisioning."""


class _TransientGitHubError(Exception):
    pass


@dataclass(frozen=True)
class RepoAnalysis:
    """One repository's resolved sandbox provisioning inputs."""

    ecosystem: EcosystemName
    base_image: str
    package_manager: PackageManager
    system_packages: tuple[str, ...]
    language_packages: tuple[str, ...]
    manifest_files: dict[str, str]
    manifest_hash: str
    default_test_command: str
    project_slug: str
    manifest_names: tuple[str, ...] = field(default=())


@retry(
    reraise=True,
    stop=stop_after_attempt(3),
    wait=wait_exponential(multiplier=0.5, max=4),
    retry=retry_if_exception_type(_TransientGitHubError),
)
async def _get_json(client: httpx.AsyncClient, url: str, params: dict[str, str]) -> Any:
    response = await client.get(url, params=params)
    if response.status_code in _RETRYABLE_STATUS:
        raise _TransientGitHubError(f"GitHub API returned {response.status_code}")
    if response.status_code >= 400:
        raise RepoAnalysisError(f"GitHub API returned {response.status_code} for {url}")
    return response.json()


def _major_minor(text: str) -> str | None:
    match = _SEMVER.search(text)
    if match is None:
        return None
    major = match.group(1)
    minor = match.group(2) or "0"
    return f"{major}.{minor}"


def _major(text: str) -> str | None:
    match = _SEMVER.search(text)
    if match is None:
        return None
    return match.group(1)


def _python_version(manifests: dict[str, str]) -> str:
    version_file = manifests.get(".python-version")
    if version_file:
        version = _major_minor(version_file.strip())
        if version:
            return f"python:{version}-slim"
    runtime = manifests.get("runtime.txt")
    if runtime:
        version = _major_minor(runtime.strip())
        if version:
            return f"python:{version}-slim"
    pyproject = manifests.get("pyproject.toml")
    if pyproject:
        try:
            data = tomllib.loads(pyproject)
        except tomllib.TOMLDecodeError:
            data = {}
        requires = data.get("project", {})
        raw = requires.get("requires-python") if isinstance(requires, dict) else None
        if isinstance(raw, str):
            version = _major_minor(raw)
            if version:
                return f"python:{version}-slim"
    return STABLE_BASE_IMAGES["python"]


def _go_version(manifests: dict[str, str]) -> str:
    version_file = manifests.get(".go-version")
    if version_file:
        version = _major_minor(version_file.strip())
        if version:
            return f"golang:{version}-alpine"
    go_mod = manifests.get("go.mod")
    if go_mod:
        toolchain = re.search(r"^\s*toolchain\s+go(\d+(?:\.\d+)*)", go_mod, re.MULTILINE)
        if toolchain:
            version = _major_minor(toolchain.group(1))
            if version:
                return f"golang:{version}-alpine"
        directive = re.search(r"^\s*go\s+(\d+(?:\.\d+)*)", go_mod, re.MULTILINE)
        if directive:
            version = _major_minor(directive.group(1))
            if version:
                return f"golang:{version}-alpine"
    return "golang:1.24-alpine"


def _node_version(manifests: dict[str, str]) -> str:
    for name in (".nvmrc", ".node-version"):
        content = manifests.get(name)
        if content:
            version = _major(content.strip())
            if version:
                return f"node:{version}-alpine"
    package = manifests.get("package.json")
    if package:
        try:
            data = json.loads(package)
        except ValueError:
            data = {}
        engines = data.get("engines") if isinstance(data, dict) else None
        raw = engines.get("node") if isinstance(engines, dict) else None
        if isinstance(raw, str):
            version = _major(raw)
            if version:
                return f"node:{version}-alpine"
    return STABLE_BASE_IMAGES["node"]


def _node_test_command(manifests: dict[str, str]) -> str:
    package = manifests.get("package.json")
    if package:
        try:
            data = json.loads(package)
        except ValueError:
            data = {}
        scripts = data.get("scripts") if isinstance(data, dict) else None
        script = scripts.get("test") if isinstance(scripts, dict) else None
        if isinstance(script, str) and script.strip():
            if "vitest" in script:
                return "npx vitest run"
            if "jest" in script:
                return "npx jest"
            return "npm test"
    return "npm test"


def _python_test_command(manifests: dict[str, str]) -> str:
    return "pytest"


def _go_test_command(manifests: dict[str, str]) -> str:
    return "go test -v ./..."


def _native_system_packages(ecosystem: EcosystemName, manifests: dict[str, str]) -> list[str]:
    combined = "\n".join(manifests.values()).lower()
    packages: list[str] = []
    rules = _PYTHON_NATIVE_PACKAGES if ecosystem == "python" else _NODE_NATIVE_PACKAGES
    if ecosystem == "go":
        return packages
    for needles, native in rules:
        if any(needle in combined for needle in needles):
            packages.extend(native)
    return sorted(set(packages))


def compute_manifest_hash(
    ecosystem: str,
    base_image: str,
    package_manager: str,
    system_packages: list[str],
    manifest_files: dict[str, str],
    dockerfile: str | None = None,
) -> str:
    """Hash the sandbox build inputs deterministically.

    ``dockerfile`` is included when known so a template change invalidates the
    cached image instead of silently reusing a stale build.
    """
    payload = {
        "ecosystem": ecosystem,
        "base_image": base_image,
        "package_manager": package_manager,
        "system_packages": sorted(system_packages),
        "manifest_files": dict(sorted(manifest_files.items())),
    }
    if dockerfile is not None:
        payload["dockerfile"] = dockerfile
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def compute_profile_image_hash(
    ecosystem: str,
    base_image: str,
    package_manager: str,
    system_packages: list[str],
    manifest_files: dict[str, str],
    dockerfile: str,
) -> str:
    """Hash the exact image build recipe (manifests plus the rendered Dockerfile)."""
    return compute_manifest_hash(
        ecosystem,
        base_image,
        package_manager,
        system_packages,
        manifest_files,
        dockerfile,
    )


def image_tag_for_project(project_slug: str, manifest_hash: str) -> str:
    """Return the deterministic per-project sandbox image tag."""
    safe_slug = re.sub(r"[^a-z0-9]+", "-", project_slug.lower()).strip("-")
    return f"verifix-sbx-{safe_slug}:{manifest_hash[:12]}"

class GitHubRepoAnalyzer:
    """Analyze a GitHub repository's manifests over the REST API."""

    def __init__(
        self,
        config: ResolvedProjectConfig,
        http_client: httpx.AsyncClient | None = None,
    ) -> None:
        self._config = config
        self._token = config.vcs.token or ""
        headers = {
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "VeriFix-Copilot",
        }
        if self._token:
            headers["Authorization"] = f"Bearer {self._token}"
        api_url = (config.vcs.api_url or "https://api.github.com").rstrip("/")
        self._owns_client = http_client is None
        self._client = http_client or httpx.AsyncClient(
            base_url=api_url,
            headers=headers,
            timeout=httpx.Timeout(30.0),
        )
        if http_client is not None:
            http_client.headers.update(headers)

    async def aclose(self) -> None:
        if self._owns_client:
            await self._client.aclose()

    async def analyze(self, repo_url: str, ref: str = "HEAD") -> RepoAnalysis:
        """Resolve the sandbox provisioning inputs for one repository ref."""
        slug = normalize_repo_slug(repo_url)
        owner, repo = slug.split("/", 1)
        tree = await _get_json(
            self._client,
            f"/repos/{owner}/{repo}/git/trees/{ref}",
            {"recursive": "1"},
        )
        paths = {
            str(entry.get("path") or "")
            for entry in (tree.get("tree") or [])
            if entry.get("type") == "blob"
        }
        ecosystem, detected_names = _detect_ecosystem(paths)
        if ecosystem is None:
            raise RepoAnalysisError(
                "No supported manifest found (pyproject.toml, requirements*.txt, "
                "package.json, or go.mod)"
            )
        names = tuple(name for name in sorted(detected_names) if name in paths)
        manifests = await self._download_manifests(owner, repo, names, ref)
        return _build_analysis(slug, ecosystem, manifests)

    async def _download_manifests(
        self,
        owner: str,
        repo: str,
        names: tuple[str, ...],
        ref: str,
    ) -> dict[str, str]:
        manifests: dict[str, str] = {}
        for name in names[:_MAX_MANIFEST_FILES]:
            payload = await _get_json(
                self._client,
                f"/repos/{owner}/{repo}/contents/{name}",
                {"ref": ref},
            )
            content = _decode_content(payload)
            if content is None:
                continue
            manifests[name] = content[:_MAX_MANIFEST_BYTES]
        return manifests


def _decode_content(payload: Any) -> str | None:
    if not isinstance(payload, dict):
        return None
    if payload.get("encoding") == "base64" and isinstance(payload.get("content"), str):
        import base64

        try:
            return base64.b64decode(payload["content"]).decode("utf-8", errors="replace")
        except ValueError:
            return None
    text = payload.get("text")
    if isinstance(text, str):
        return text
    return None


def _detect_ecosystem(paths: set[str]) -> tuple[EcosystemName | None, set[str]]:
    go_names = {name for name in paths if name in _GO_MANIFEST_NAMES}
    if "go.mod" in paths:
        return "go", go_names
    node_names = {name for name in paths if name in _NODE_MANIFEST_NAMES}
    if "package.json" in paths:
        return "node", node_names
    python_names = {
        name
        for name in paths
        if name in _PYTHON_MANIFEST_NAMES
        or (name.startswith("requirements") and name.endswith(".txt"))
    }
    if python_names:
        return "python", python_names
    return None, set()


def _build_analysis(
    project_slug: str,
    ecosystem: EcosystemName,
    manifests: dict[str, str],
) -> RepoAnalysis:
    system_packages = _native_system_packages(ecosystem, manifests)
    if ecosystem == "python":
        base_image = _python_version(manifests)
        package_manager: PackageManager = (
            "poetry"
            if "poetry.lock" in manifests
            else "uv"
            if "uv.lock" in manifests
            else "pip"
        )
        test_command = _python_test_command(manifests)
        language_packages: tuple[str, ...] = ("pytest",)
    elif ecosystem == "node":
        base_image = _node_version(manifests)
        package_manager = (
            "pnpm"
            if "pnpm-lock.yaml" in manifests
            else "yarn"
            if "yarn.lock" in manifests
            else "npm"
        )
        test_command = _node_test_command(manifests)
        language_packages = ("vitest",)
    else:
        base_image = _go_version(manifests)
        package_manager = "go"
        test_command = _go_test_command(manifests)
        language_packages = ()

    manifest_hash = compute_manifest_hash(
        ecosystem,
        base_image,
        package_manager,
        system_packages,
        manifests,
    )
    return RepoAnalysis(
        ecosystem=ecosystem,
        base_image=base_image,
        package_manager=package_manager,
        system_packages=tuple(system_packages),
        language_packages=language_packages,
        manifest_files=manifests,
        manifest_hash=manifest_hash,
        default_test_command=test_command,
        project_slug=project_slug,
        manifest_names=tuple(sorted(manifests)),
    )
