from __future__ import annotations

from pathlib import Path

from app.sandbox.dependency_probe import (
    declared_python_dependencies,
    dependency_preflight_command,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
DEMO_DIR = REPO_ROOT / "demo-target-service"
SANDBOX_DIR = REPO_ROOT / "backend" / "sandbox"


def test_dependency_probe_parses_pyproject_and_aliases(tmp_path: Path) -> None:
    (tmp_path / "pyproject.toml").write_text(
        """[project]
name = "orders"
dependencies = [
    "fastapi>=0.115",
    "sentry-sdk>=3.0",
    "uvicorn[standard]>=0.30",
    "-e .",
    "-r base.txt",
]
""",
        encoding="utf-8",
    )

    assert declared_python_dependencies(tmp_path) == [
        "fastapi",
        "sentry_sdk",
        "uvicorn",
    ]
    assert dependency_preflight_command(tmp_path) == [
        "python",
        "-c",
        "import fastapi, sentry_sdk, uvicorn",
    ]


def test_dependency_probe_skips_repositories_without_python_metadata(
    tmp_path: Path,
) -> None:
    assert declared_python_dependencies(tmp_path) == []
    assert dependency_preflight_command(tmp_path) is None


def test_demo_declared_dependencies_are_covered_by_sandbox_requirements(
    tmp_path: Path,
) -> None:
    (tmp_path / "requirements.txt").write_text(
        (SANDBOX_DIR / "requirements.txt").read_text(encoding="utf-8"),
        encoding="utf-8",
    )
    demo_dependencies = set(declared_python_dependencies(DEMO_DIR))
    sandbox_dependencies = set(declared_python_dependencies(tmp_path))

    assert demo_dependencies
    assert demo_dependencies <= sandbox_dependencies
    assert "requirements.txt" in (SANDBOX_DIR / "Dockerfile").read_text(
        encoding="utf-8"
    )
