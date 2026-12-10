"""Sandbox dependency preflight for Python repositories."""

from __future__ import annotations

import re
import tomllib
from pathlib import Path

_SPEC_SPLIT = re.compile(r"[\s<>=!~;\[\]@]")
_IMPORT_ALIASES = {
    "beautifulsoup4": "bs4",
    "pillow": "PIL",
    "python-dateutil": "dateutil",
    "pyyaml": "yaml",
    "sentry-sdk": "sentry_sdk",
    "scikit-learn": "sklearn",
}
_SKIP_PREFIXES = ("-e", "git+", "http:", "https:", "file:", ".")


def _package_name(spec: str) -> str | None:
    value = spec.strip()
    if (
        not value
        or value.startswith("-")
        or "://" in value
        or value.startswith("git@")
        or value.startswith(_SKIP_PREFIXES)
    ):
        return None
    name = _SPEC_SPLIT.split(value, maxsplit=1)[0].strip()
    if not name or name.startswith((".", "/")):
        return None
    return name


def _import_name(package: str) -> str:
    canonical = package.lower().replace("_", "-")
    return _IMPORT_ALIASES.get(canonical, canonical.replace("-", "_"))


def _pyproject_dependencies(repo: Path) -> list[str]:
    path = repo / "pyproject.toml"
    if not path.is_file():
        return []
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError):
        return []

    specifications: list[str] = []
    project = data.get("project")
    if isinstance(project, dict):
        deps = project.get("dependencies")
        if isinstance(deps, list):
            specifications.extend(str(item) for item in deps)

    return specifications


def declared_python_dependencies(repo: Path) -> list[str]:
    """Return normalized module names declared by a Python project."""
    names: set[str] = set()
    for spec in _pyproject_dependencies(repo):
        package = _package_name(spec)
        if package:
            names.add(_import_name(package))
    requirements = repo / "requirements.txt"
    if requirements.is_file():
        for line in requirements.read_text(encoding="utf-8", errors="replace").splitlines():
            package = _package_name(line.split("#", 1)[0])
            if package:
                names.add(_import_name(package))
    return sorted(names)


def dependency_preflight_command(repo: Path) -> list[str] | None:
    """Build an import-only probe for declared dependencies, when any exist."""
    names = declared_python_dependencies(repo)
    if not names:
        return None
    return ["python", "-c", "import " + ", ".join(names)]
