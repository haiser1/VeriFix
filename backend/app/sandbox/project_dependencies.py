"""Resolve project manifests into a reproducible sandbox dependency layer."""

from __future__ import annotations

import hashlib
import json
import re
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Any

_MAX_MANIFEST_BYTES = 20 * 1024 * 1024
_TEST_GROUP_TOKENS = ("test", "dev")
_SECRET_URL = re.compile(r"https?://[^/\s]+@", re.IGNORECASE)
_NODE_LOCKFILES = (
    "package-lock.json",
    "npm-shrinkwrap.json",
    "pnpm-lock.yaml",
    "yarn.lock",
    "bun.lockb",
)


@dataclass(frozen=True)
class ProjectDependencyPlan:
    """Dependency files and install commands for one repository image layer."""

    ecosystem: str
    fingerprint: str
    files: dict[str, bytes]
    install_commands: tuple[str, ...]
    install_user: str
    workdir: str


def _read_bytes(path: Path) -> bytes | None:
    if path.is_symlink() or not path.is_file():
        return None
    try:
        if path.stat().st_size > _MAX_MANIFEST_BYTES:
            return None
        return path.read_bytes()
    except OSError:
        return None


def _safe_spec(value: str) -> str | None:
    value = value.strip()
    if not value or value.startswith(("-", ".", "/")):
        return None
    if "://" in value or value.startswith("git@"):
        return None
    return value


def _is_test_group(name: str) -> bool:
    lowered = name.lower()
    return any(token in lowered for token in _TEST_GROUP_TOKENS)


def _sanitize_requirements(text: str) -> str:
    lines: list[str] = []
    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith(("-e ", "-e.", "--editable ", "--editable=")):
            continue
        if _SECRET_URL.search(stripped):
            continue
        lines.append(line)
    return "\n".join(lines).strip() + "\n" if lines else ""


def _requirement_files(repo: Path) -> dict[str, bytes]:
    paths: dict[str, Path] = {}
    for pattern in ("requirements*.txt", "constraints*.txt"):
        for path in repo.glob(pattern):
            paths[path.relative_to(repo).as_posix()] = path
    for directory in ("requirements", "constraints"):
        base = repo / directory
        if not base.is_dir():
            continue
        for path in base.rglob("*.txt"):
            paths[path.relative_to(repo).as_posix()] = path
    files: dict[str, bytes] = {}
    for name, path in paths.items():
        data = _read_bytes(path)
        if data is not None:
            files[name] = data
    return files


def _has_installable_requirement(text: str) -> bool:
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if stripped.startswith(("-r ", "--requirement ")):
            return True
        if stripped.startswith("-"):
            continue
        return True
    return False


def _requirements_plan(repo: Path) -> tuple[dict[str, bytes], tuple[str, ...]] | None:
    files = _requirement_files(repo)
    if not files:
        return None
    main_name = "requirements.txt" if "requirements.txt" in files else None
    if main_name is None:
        candidates = sorted(name for name in files if name.startswith("requirements"))
        if not candidates:
            return None
        main_name = candidates[0]

    for name, data in files.items():
        files[name] = _sanitize_requirements(data.decode("utf-8", errors="replace")).encode(
            "utf-8"
        )
    sanitized = files[main_name].decode("utf-8")
    if not _has_installable_requirement(sanitized):
        fallback = _pyproject_specs(repo) or _pipfile_specs(repo)
        if fallback:
            sanitized = "\n".join(fallback) + "\n"
    files["verifix-requirements.txt"] = sanitized.encode("utf-8")
    command = (
        "/opt/venv/bin/pip install --no-cache-dir "
        "-r /opt/project/verifix-requirements.txt"
    )
    return files, (command if _has_installable_requirement(sanitized) else "true",)


def _pyproject_specs(repo: Path) -> list[str]:
    path = repo / "pyproject.toml"
    data_bytes = _read_bytes(path)
    if data_bytes is None:
        return []
    try:
        data = tomllib.loads(data_bytes.decode("utf-8"))
    except (UnicodeDecodeError, tomllib.TOMLDecodeError):
        return []

    specs: list[str] = []
    project = data.get("project")
    if isinstance(project, dict):
        dependencies = project.get("dependencies")
        if isinstance(dependencies, list):
            specs.extend(str(item) for item in dependencies)
        optional = project.get("optional-dependencies")
        if isinstance(optional, dict):
            for name, values in optional.items():
                if _is_test_group(str(name)) and isinstance(values, list):
                    specs.extend(str(item) for item in values)

    groups = data.get("dependency-groups")
    if isinstance(groups, dict):
        for name, values in groups.items():
            if _is_test_group(str(name)) and isinstance(values, list):
                specs.extend(str(item) for item in values if isinstance(item, str))

    tool = data.get("tool")
    poetry = tool.get("poetry") if isinstance(tool, dict) else None
    if isinstance(poetry, dict):
        poetry_dependencies = poetry.get("dependencies")
        if isinstance(poetry_dependencies, dict):
            for name, value in poetry_dependencies.items():
                if str(name).lower() != "python":
                    spec = _poetry_requirement(str(name), value)
                    if spec is not None:
                        specs.append(spec)
        poetry_groups = poetry.get("group")
        if isinstance(poetry_groups, dict):
            for name, group in poetry_groups.items():
                if not _is_test_group(str(name)) or not isinstance(group, dict):
                    continue
                group_deps = group.get("dependencies")
                if isinstance(group_deps, dict):
                    for dep_name, value in group_deps.items():
                        spec = _poetry_requirement(str(dep_name), value)
                        if spec is not None:
                            specs.append(spec)
        legacy_dev = poetry.get("dev-dependencies")
        if isinstance(legacy_dev, dict):
            for name, value in legacy_dev.items():
                spec = _poetry_requirement(str(name), value)
                if spec is not None:
                    specs.append(spec)

    return [spec for item in specs if (spec := _safe_spec(item)) is not None]


def _poetry_requirement(name: str, value: Any) -> str | None:
    version = ""
    markers = ""
    if isinstance(value, str):
        version = value
    elif isinstance(value, dict):
        raw_version = value.get("version")
        if isinstance(raw_version, str):
            version = raw_version
        raw_markers = value.get("markers")
        if isinstance(raw_markers, str):
            markers = raw_markers
    else:
        return None

    if not version or version == "*":
        spec = name
    elif version.startswith("^"):
        spec = _caret_requirement(name, version[1:])
    elif version.startswith("~"):
        spec = _tilde_requirement(name, version[1:])
    elif version[0].isdigit():
        spec = f"{name}=={version}"
    else:
        spec = f"{name}{version}"
    if markers:
        spec = f"{spec}; {markers}"
    return _safe_spec(spec)


def _version_parts(version: str) -> list[int]:
    parts: list[int] = []
    for part in version.split("."):
        digits = re.match(r"\d+", part)
        if digits is None:
            break
        parts.append(int(digits.group()))
    return parts


def _caret_requirement(name: str, version: str) -> str:
    parts = _version_parts(version)
    if not parts:
        return name
    major = parts[0]
    minor = parts[1] if len(parts) > 1 else 0
    patch = parts[2] if len(parts) > 2 else 0
    if major > 0:
        upper = f"{major + 1}.0.0"
    elif minor > 0:
        upper = f"0.{minor + 1}.0"
    else:
        upper = f"0.0.{patch + 1}"
    return f"{name}>={version},<{upper}"


def _tilde_requirement(name: str, version: str) -> str:
    parts = _version_parts(version)
    if not parts:
        return name
    major = parts[0]
    upper = f"{major + 1}" if len(parts) == 1 else f"{major}.{parts[1] + 1}"
    return f"{name}>={version},<{upper}"


def _pipfile_specs(repo: Path) -> list[str]:
    data_bytes = _read_bytes(repo / "Pipfile")
    if data_bytes is None:
        return []
    try:
        data = tomllib.loads(data_bytes.decode("utf-8"))
    except (UnicodeDecodeError, tomllib.TOMLDecodeError):
        return []

    specs: list[str] = []
    for section in ("packages", "dev-packages"):
        entries = data.get(section)
        if not isinstance(entries, dict):
            continue
        for name, value in entries.items():
            version = ""
            if isinstance(value, str):
                version = value
            elif isinstance(value, dict) and isinstance(value.get("version"), str):
                version = str(value["version"])
            if not version or version == "*":
                spec = str(name)
            elif version[0].isdigit():
                spec = f"{name}=={version}"
            else:
                spec = f"{name}{version}"
            safe = _safe_spec(spec)
            if safe is not None:
                specs.append(safe)
    return specs


def _python_plan(repo: Path) -> tuple[dict[str, bytes], tuple[str, ...]] | None:
    requirements = _requirements_plan(repo)
    if requirements is not None:
        return requirements

    specs = _pyproject_specs(repo) or _pipfile_specs(repo)
    if not specs:
        return None
    content = ("\n".join(specs) + "\n").encode("utf-8")
    files = {"verifix-requirements.txt": content}
    command = (
        "/opt/venv/bin/pip install --no-cache-dir "
        "-r /opt/project/verifix-requirements.txt"
    )
    return files, (command,)


def _node_plan(repo: Path) -> tuple[dict[str, bytes], tuple[str, ...]] | None:
    package_bytes = _read_bytes(repo / "package.json")
    if package_bytes is None:
        return None
    try:
        package = json.loads(package_bytes.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return None
    if not isinstance(package, dict):
        return None

    files = {"package.json": package_bytes}
    lock_name = ""
    lock_bytes = b""
    for name in _NODE_LOCKFILES:
        data = _read_bytes(repo / name)
        if data is not None:
            files[name] = data
            lock_name = name
            lock_bytes = data
            break

    package_manager = str(package.get("packageManager") or "")
    manager_name, _, manager_version = package_manager.partition("@")
    if lock_name == "pnpm-lock.yaml":
        version = f"@{manager_version}" if manager_name == "pnpm" and manager_version else ""
        install = f"npm install -g pnpm{version} && pnpm install --frozen-lockfile"
    elif lock_name == "yarn.lock":
        berry = b"__metadata:" in lock_bytes
        version = f"@{manager_version}" if manager_name == "yarn" and manager_version else ""
        if berry or (manager_name == "yarn" and not manager_version.startswith("1")):
            yarn_package = f"@yarnpkg/cli-dist{version}"
            flag = "--immutable"
        else:
            yarn_package = f"yarn{version or '@1'}"
            flag = "--frozen-lockfile"
        install = f"npm install -g {yarn_package} && yarn install {flag}"
    elif lock_name == "bun.lockb":
        return None
    elif lock_name:
        install = "npm ci --no-audit --no-fund"
    else:
        install = "npm install --no-audit --no-fund"

    return files, (install, "chown -R verifix:verifix /workspace")


def _go_plan(repo: Path) -> tuple[dict[str, bytes], tuple[str, ...]] | None:
    go_mod = _read_bytes(repo / "go.mod")
    if go_mod is None:
        return None
    files = {"go.mod": go_mod}
    go_sum = _read_bytes(repo / "go.sum")
    if go_sum is not None:
        files["go.sum"] = go_sum
    return files, ("go mod download all",)


def _fingerprint(
    ecosystem: str,
    files: dict[str, bytes],
    commands: tuple[str, ...],
    install_user: str,
    workdir: str,
) -> str:
    payload = {
        "ecosystem": ecosystem,
        "files": {
            name: hashlib.sha256(data).hexdigest() for name, data in sorted(files.items())
        },
        "commands": list(commands),
        "install_user": install_user,
        "workdir": workdir,
    }
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def build_project_dependency_plan(
    repo_dir: str | Path, ecosystem: str
) -> ProjectDependencyPlan | None:
    """Return a dependency layer plan derived only from repository manifests/locks."""
    repo = Path(repo_dir)
    if ecosystem == "python":
        resolved = _python_plan(repo)
        install_user = "root"
        workdir = "/opt/project"
    elif ecosystem == "node":
        resolved = _node_plan(repo)
        install_user = "root"
        workdir = "/workspace"
    elif ecosystem == "go":
        resolved = _go_plan(repo)
        install_user = "verifix"
        workdir = "/workspace"
    else:
        return None

    if resolved is None:
        return None
    files, commands = resolved
    return ProjectDependencyPlan(
        ecosystem=ecosystem,
        fingerprint=_fingerprint(ecosystem, files, commands, install_user, workdir),
        files=files,
        install_commands=commands,
        install_user=install_user,
        workdir=workdir,
    )
