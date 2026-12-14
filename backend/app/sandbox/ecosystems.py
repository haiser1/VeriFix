"""Supported sandbox ecosystems and their deterministic build defaults."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

EcosystemName = Literal["python", "node", "go"]
OsFamily = Literal["debian", "alpine"]


@dataclass(frozen=True)
class EcosystemSpec:
    """Immutable defaults for one language ecosystem."""

    ecosystem: EcosystemName
    os_family: OsFamily
    default_base_image: str
    default_system_packages: tuple[str, ...]
    default_language_packages: tuple[str, ...]
    default_test_command: str
    static_check_command: str


ECOSYSTEM_SPECS: dict[EcosystemName, EcosystemSpec] = {
    "python": EcosystemSpec(
        ecosystem="python",
        os_family="debian",
        default_base_image="python:3.12-slim",
        default_system_packages=("git", "ca-certificates"),
        default_language_packages=(
            "fastapi>=0.115",
            "httpx>=0.27",
            "pydantic>=2.8",
            "pytest>=8.2",
            "sentry-sdk>=3.0",
            "uvicorn[standard]>=0.30",
        ),
        default_test_command="python -m pytest -q",
        static_check_command="python -m py_compile",
    ),
    "node": EcosystemSpec(
        ecosystem="node",
        os_family="alpine",
        default_base_image="node:20-alpine",
        default_system_packages=("git", "ca-certificates", "bash"),
        default_language_packages=("tsx", "vitest"),
        default_test_command="npm test",
        static_check_command="node --check",
    ),
    "go": EcosystemSpec(
        ecosystem="go",
        os_family="alpine",
        default_base_image="golang:1.22-alpine",
        default_system_packages=("git", "ca-certificates", "gcc", "musl-dev"),
        default_language_packages=(),
        default_test_command="go test ./...",
        static_check_command="go vet ./...",
    ),
}

BASE_IMAGE_PATTERNS: dict[EcosystemName, str] = {
    "python": r"^python:3\.\d{2}(\.\d+)?-slim$",
    "node": r"^node:\d{2}-alpine$",
    "go": r"^golang:(1\.\d{2}(\.\d+)?-)?alpine$",
}

STABLE_BASE_IMAGES: dict[EcosystemName, str] = {
    "python": "python:3.12-slim",
    "node": "node:22-alpine",
    "go": "golang:alpine",
}


def get_ecosystem_spec(ecosystem: str) -> EcosystemSpec:
    if ecosystem not in ECOSYSTEM_SPECS:
        raise ValueError(f"Unsupported ecosystem: {ecosystem}")
    return ECOSYSTEM_SPECS[ecosystem]
