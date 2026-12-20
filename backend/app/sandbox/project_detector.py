"""Detect repository language ecosystem and deterministic sandbox test commands.

The detector prefers an explicit project test command when configured. Otherwise
it inspects root manifests and source files, returning an immutable runtime
profile that agents use for prompts, reproduction test generation, and
verification.
"""

from __future__ import annotations

import json
import shlex
from dataclasses import dataclass, replace
from pathlib import Path, PurePosixPath
from typing import Any, Literal

Ecosystem = Literal[
    "python",
    "javascript",
    "typescript",
    "go",
    "rust",
    "java",
    "kotlin",
    "ruby",
    "php",
    "dotnet",
    "c",
    "cpp",
    "swift",
    "elixir",
    "dart",
]
TestRunner = Literal[
    "pytest",
    "vitest",
    "jest",
    "node_test",
    "npm_test",
    "go_test",
    "cargo_test",
    "maven_test",
    "gradle_test",
    "rspec",
    "minitest",
    "phpunit",
    "dotnet_test",
    "ctest",
    "make_test",
    "swift_test",
    "mix_test",
    "dart_test",
    "custom",
]

# Generated pytest reproductions live outside the repo's own test tree so a
# `tests/conftest.py` (DB setup, autouse fixtures) can never break them, and
# pytest's default `norecursedirs` keeps them out of the repo's full suite.
ARTIFACT_DIR = ".verifix"
REPRO_ISOLATION_DIR = f"{ARTIFACT_DIR}/repro"

_FORBIDDEN_SHELL_TOKENS = frozenset({"&&", "||", ";", "|", ">", ">>", "<", "$(", "`"})
_EXCLUDED_SCAN_PARTS = frozenset(
    {
        ".git",
        ".venv",
        "venv",
        "node_modules",
        "__pycache__",
        ".pytest_cache",
        ".mypy_cache",
        ".ruff_cache",
        ".next",
        "dist",
        "build",
        "target",
        "vendor",
    }
)


@dataclass(frozen=True)
class ProjectRuntimeProfile:
    ecosystem: Ecosystem
    test_runner: TestRunner
    verify_command: list[str]
    preferred_test_dir: str = "tests"
    preferred_test_extension: str = ".py"
    has_dockerfile: bool = False
    is_nuxt: bool = False
    include_node_modules: bool = False
    language: str = "python"
    framework: str = ""
    package_manager: str = ""
    preferred_test_filename: str = "test_repro.py"
    notes: tuple[str, ...] = ()

    @property
    def preferred_test_path(self) -> str:
        if self.preferred_test_dir in {"", "."}:
            return self.preferred_test_filename
        return f"{self.preferred_test_dir}/{self.preferred_test_filename}"

    def repro_command(self, test_path: str) -> list[str]:
        """Return the sandbox command for one generated reproduction test."""
        suffix = Path(test_path).suffix.lower()
        stem = Path(test_path).stem

        if self.test_runner == "custom":
            return list(self.verify_command)
        if self.ecosystem == "python" or suffix == ".py":
            command = ["python", "-m", "pytest", "-q", "--tb=short"]
            if _is_isolated_repro_path(test_path):
                # Load only the isolation directory's conftests: a repo
                # tests/conftest.py must not gate the reproduction.
                command.append(f"--confcutdir={REPRO_ISOLATION_DIR}")
            return [*command, test_path]
        if self.test_runner == "vitest":
            return ["npx", "--no-install", "vitest", "run", test_path]
        if self.test_runner == "jest":
            return ["npx", "--no-install", "jest", test_path]
        if self.test_runner == "npm_test":
            return ["npm", "test"]
        if self.ecosystem in {"javascript", "typescript"}:
            if suffix in {".ts", ".tsx", ".mts", ".cts"}:
                return ["tsx", "--test", test_path]
            return ["node", "--test", test_path]
        if self.ecosystem == "go":
            return ["go", "test", "./..."]
        if self.ecosystem == "rust":
            return ["cargo", "test", "--quiet", "--test", stem]
        if self.test_runner in {"maven_test", "gradle_test"}:
            return list(self.verify_command)
        if self.test_runner == "rspec":
            prefix = ["bundle", "exec"] if self.package_manager == "bundler" else []
            return [*prefix, "rspec", test_path]
        if self.test_runner == "minitest":
            prefix = ["bundle", "exec"] if self.package_manager == "bundler" else []
            return [*prefix, "ruby", "-Itest", test_path]
        if self.test_runner == "phpunit":
            executable = (
                "vendor/bin/phpunit" if self.package_manager == "composer-vendor" else "phpunit"
            )
            return [executable, test_path]
        if self.test_runner == "dotnet_test":
            return ["dotnet", "test", "--nologo", "--filter", f"FullyQualifiedName~{stem}"]
        if self.test_runner == "swift_test":
            return ["swift", "test", "--filter", stem]
        if self.test_runner == "mix_test":
            return ["mix", "test", test_path]
        if self.test_runner == "dart_test":
            executable = "flutter" if self.framework == "flutter" else "dart"
            return [executable, "test", test_path]
        return list(self.verify_command)


def _is_isolated_repro_path(test_path: str) -> bool:
    return PurePosixPath(test_path.replace("\\", "/")).parts[:2] == tuple(
        REPRO_ISOLATION_DIR.split("/")
    )


def _parse_override_command(raw: str | None) -> list[str] | None:
    if not raw or not raw.strip():
        return None
    try:
        tokens = shlex.split(raw.strip())
    except ValueError:
        return None
    if not tokens or any(tok in _FORBIDDEN_SHELL_TOKENS for tok in tokens):
        return None
    return tokens


def _read_text(repo: Path, *names: str) -> str:
    chunks: list[str] = []
    for name in names:
        path = repo / name
        if not path.is_file() or path.is_symlink():
            continue
        try:
            chunks.append(path.read_text(encoding="utf-8", errors="replace")[:200_000])
        except OSError:
            continue
    return "\n".join(chunks)


def _read_package_json(repo: Path) -> dict[str, Any] | None:
    pkg_path = repo / "package.json"
    if not pkg_path.is_file():
        return None
    try:
        data = json.loads(pkg_path.read_text(encoding="utf-8", errors="replace"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _has_file(repo: Path, *names: str) -> bool:
    return any((repo / name).is_file() for name in names)


def _has_suffix(repo: Path, suffixes: set[str], limit: int = 500) -> bool:
    scanned = 0
    for path in repo.rglob("*"):
        relative_parts = path.relative_to(repo).parts
        if any(part in _EXCLUDED_SCAN_PARTS for part in relative_parts):
            continue
        if not path.is_file() or path.is_symlink():
            continue
        scanned += 1
        if path.suffix.lower() in suffixes:
            return True
        if scanned >= limit:
            break
    return False


def _has_executable(repo: Path, name: str) -> bool:
    path = repo / name
    return path.is_file() and bool(path.stat().st_mode & 0o111)


def _framework(text: str, markers: tuple[tuple[str, str], ...]) -> str:
    lowered = text.lower()
    for marker, name in markers:
        if marker in lowered:
            return name
    return ""


def _has_dockerfile(repo: Path) -> bool:
    return (
        (repo / "Dockerfile").is_file()
        or (repo / "docker-compose.yml").is_file()
        or (repo / "docker-compose.yaml").is_file()
        or (repo / "compose.yml").is_file()
    )


def _python_profile(repo: Path, has_dockerfile: bool) -> ProjectRuntimeProfile:
    manifest = _read_text(
        repo,
        "pyproject.toml",
        "requirements.txt",
        "requirements-dev.txt",
        "setup.py",
        "setup.cfg",
        "Pipfile",
        "pytest.ini",
        "tox.ini",
    )
    framework = _framework(
        manifest,
        (
            ("fastapi", "fastapi"),
            ("django", "django"),
            ("flask", "flask"),
            ("starlette", "starlette"),
            ("pytest", "pytest"),
        ),
    )
    return ProjectRuntimeProfile(
        ecosystem="python",
        test_runner="pytest",
        verify_command=["python", "-m", "pytest", "-q", "--tb=short"],
        preferred_test_dir="tests",
        preferred_test_extension=".py",
        has_dockerfile=has_dockerfile,
        language="Python",
        framework=framework,
        package_manager=(
            "uv"
            if (repo / "uv.lock").is_file()
            else "poetry"
            if (repo / "poetry.lock").is_file()
            else "pip"
        ),
        preferred_test_filename="test_repro.py",
    )


def _node_profile(
    repo: Path,
    pkg: dict[str, Any],
    has_dockerfile: bool,
) -> ProjectRuntimeProfile:
    deps: dict[str, Any] = {}
    for section in ("dependencies", "devDependencies"):
        val = pkg.get(section)
        if isinstance(val, dict):
            deps.update(val)
    raw_scripts = pkg.get("scripts")
    scripts = raw_scripts if isinstance(raw_scripts, dict) else {}
    test_script = str(scripts.get("test") or "")

    is_nuxt = any(k in deps for k in ("nuxt", "nuxt3", "@nuxt/kit")) or any(
        (repo / name).is_file() for name in ("nuxt.config.ts", "nuxt.config.js", "nuxt.config.mjs")
    )
    is_ts = (repo / "tsconfig.json").is_file() or "typescript" in deps
    ecosystem: Ecosystem = "typescript" if is_ts else "javascript"
    preferred_ext = ".ts" if is_ts else ".js"
    preferred_dir = (
        "test" if (repo / "test").is_dir() and not (repo / "tests").is_dir() else "tests"
    )
    include_node_modules = (repo / "node_modules").is_dir()
    framework = (
        "nuxt"
        if is_nuxt
        else _framework(
            " ".join(deps),
            (
                ("next", "next"),
                ("@remix-run", "remix"),
                ("@sveltejs/kit", "sveltekit"),
                ("nest", "nestjs"),
                ("react", "react"),
                ("vue", "vue"),
            ),
        )
    )
    package_manager = (
        "pnpm"
        if (repo / "pnpm-lock.yaml").is_file()
        else "yarn"
        if (repo / "yarn.lock").is_file()
        else "bun"
        if (repo / "bun.lockb").is_file()
        else "npm"
    )

    if "vitest" in deps or "vitest" in test_script.lower():
        runner: TestRunner = "vitest"
        verify_cmd = ["npx", "--no-install", "vitest", "run"]
    elif "jest" in deps or "jest" in test_script.lower():
        runner = "jest"
        verify_cmd = ["npx", "--no-install", "jest"]
    elif test_script and "no test specified" not in test_script.lower():
        runner = "npm_test"
        verify_cmd = ["npm", "test"]
    else:
        runner = "node_test"
        verify_cmd = ["tsx", "--test"] if is_ts else ["node", "--test"]

    filename = f"repro.test{preferred_ext}"
    return ProjectRuntimeProfile(
        ecosystem=ecosystem,
        test_runner=runner,
        verify_command=verify_cmd,
        preferred_test_dir=preferred_dir,
        preferred_test_extension=preferred_ext,
        has_dockerfile=has_dockerfile,
        is_nuxt=is_nuxt,
        include_node_modules=include_node_modules,
        language="TypeScript" if is_ts else "JavaScript",
        framework=framework,
        package_manager=package_manager,
        preferred_test_filename=filename,
    )


def _go_profile(repo: Path, has_dockerfile: bool) -> ProjectRuntimeProfile:
    manifest = _read_text(repo, "go.mod")
    framework = _framework(
        manifest,
        (
            ("gin-gonic/gin", "gin"),
            ("labstack/echo", "echo"),
            ("gofiber/fiber", "fiber"),
            ("go-chi/chi", "chi"),
            ("gorilla/mux", "gorilla-mux"),
        ),
    )
    return ProjectRuntimeProfile(
        ecosystem="go",
        test_runner="go_test",
        verify_command=["go", "test", "./..."],
        preferred_test_dir=".",
        preferred_test_extension=".go",
        has_dockerfile=has_dockerfile,
        language="Go",
        framework=framework,
        package_manager="go-modules",
        preferred_test_filename="repro_test.go",
    )


def _rust_profile(repo: Path, has_dockerfile: bool) -> ProjectRuntimeProfile:
    manifest = _read_text(repo, "Cargo.toml")
    framework = _framework(
        manifest,
        (
            ("axum", "axum"),
            ("actix-web", "actix-web"),
            ("rocket", "rocket"),
            ("warp", "warp"),
            ("poem", "poem"),
        ),
    )
    return ProjectRuntimeProfile(
        ecosystem="rust",
        test_runner="cargo_test",
        verify_command=["cargo", "test", "--quiet"],
        preferred_test_dir="tests",
        preferred_test_extension=".rs",
        has_dockerfile=has_dockerfile,
        language="Rust",
        framework=framework,
        package_manager="cargo",
        preferred_test_filename="repro.rs",
    )


def _jvm_profile(repo: Path, has_dockerfile: bool) -> ProjectRuntimeProfile:
    is_gradle = _has_file(
        repo, "build.gradle", "build.gradle.kts", "settings.gradle", "settings.gradle.kts"
    )
    is_maven = (repo / "pom.xml").is_file()
    is_kotlin = (repo / "src" / "main" / "kotlin").is_dir() or _has_suffix(repo, {".kt"})
    ecosystem: Ecosystem = "kotlin" if is_kotlin else "java"
    manifest = _read_text(repo, "pom.xml", "build.gradle", "build.gradle.kts", "settings.gradle")
    framework = _framework(
        manifest,
        (
            ("spring-boot", "spring-boot"),
            ("quarkus", "quarkus"),
            ("micronaut", "micronaut"),
        ),
    )
    test_ext = ".kt" if is_kotlin else ".java"
    filename = "ReproTest.kt" if is_kotlin else "ReproTest.java"

    if is_maven and not is_gradle:
        runner: TestRunner = "maven_test"
        command = (
            ["./mvnw", "-q", "test"] if _has_executable(repo, "mvnw") else ["mvn", "-q", "test"]
        )
        package_manager = "maven"
    else:
        runner = "gradle_test"
        command = (
            ["./gradlew", "test", "--no-daemon", "-q"]
            if _has_executable(repo, "gradlew")
            else ["gradle", "test", "--no-daemon", "-q"]
        )
        package_manager = "gradle"

    return ProjectRuntimeProfile(
        ecosystem=ecosystem,
        test_runner=runner,
        verify_command=command,
        preferred_test_dir="src/test/java" if not is_kotlin else "src/test/kotlin",
        preferred_test_extension=test_ext,
        has_dockerfile=has_dockerfile,
        language="Kotlin" if is_kotlin else "Java",
        framework=framework,
        package_manager=package_manager,
        preferred_test_filename=filename,
    )


def _ruby_profile(repo: Path, has_dockerfile: bool) -> ProjectRuntimeProfile:
    manifest = _read_text(repo, "Gemfile", "Rakefile")
    framework = _framework(manifest, (("rails", "rails"), ("sinatra", "sinatra")))
    use_rspec = (
        (repo / "spec").is_dir() or (repo / ".rspec").is_file() or "rspec" in manifest.lower()
    )
    has_bundle = (repo / "Gemfile").is_file()
    if use_rspec:
        runner: TestRunner = "rspec"
        command = ["bundle", "exec", "rspec"] if has_bundle else ["rspec"]
        test_dir = "spec"
        filename = "repro_spec.rb"
    else:
        runner = "minitest"
        command = (
            ["bundle", "exec", "rake", "test"]
            if has_bundle and (repo / "Rakefile").is_file()
            else ["rake", "test"]
            if (repo / "Rakefile").is_file()
            else [
                "ruby",
                "-Itest",
                "-e",
                "Dir['test/**/*_test.rb'].sort.each { |f| require File.expand_path(f) }",
            ]
        )
        test_dir = "test"
        filename = "repro_test.rb"
    return ProjectRuntimeProfile(
        ecosystem="ruby",
        test_runner=runner,
        verify_command=command,
        preferred_test_dir=test_dir,
        preferred_test_extension=".rb",
        has_dockerfile=has_dockerfile,
        language="Ruby",
        framework=framework,
        package_manager="bundler" if has_bundle else "",
        preferred_test_filename=filename,
    )


def _php_profile(repo: Path, has_dockerfile: bool) -> ProjectRuntimeProfile:
    manifest = _read_text(repo, "composer.json")
    framework = _framework(manifest, (("laravel/framework", "laravel"), ("symfony/", "symfony")))
    vendor_binary = repo / "vendor" / "bin" / "phpunit"
    package_manager = "composer-vendor" if vendor_binary.is_file() else "composer"
    command = ["vendor/bin/phpunit"] if package_manager == "composer-vendor" else ["phpunit"]
    return ProjectRuntimeProfile(
        ecosystem="php",
        test_runner="phpunit",
        verify_command=command,
        preferred_test_dir="tests",
        preferred_test_extension=".php",
        has_dockerfile=has_dockerfile,
        language="PHP",
        framework=framework,
        package_manager=package_manager,
        preferred_test_filename="ReproTest.php",
    )


def _dotnet_profile(repo: Path, has_dockerfile: bool) -> ProjectRuntimeProfile:
    manifest = _read_text(repo, "global.json") + " ".join(
        path.read_text(encoding="utf-8", errors="replace")[:50_000]
        for path in list(repo.glob("*.csproj")) + list(repo.glob("*.sln"))[:3]
        if path.is_file()
    )
    framework = _framework(
        manifest,
        (("xunit", "xunit"), ("nunit", "nunit"), ("mstest", "mstest")),
    )
    return ProjectRuntimeProfile(
        ecosystem="dotnet",
        test_runner="dotnet_test",
        verify_command=["dotnet", "test", "--nologo"],
        preferred_test_dir="tests",
        preferred_test_extension=".cs",
        has_dockerfile=has_dockerfile,
        language="C#",
        framework=framework,
        package_manager="nuget",
        preferred_test_filename="ReproTests.cs",
    )


def _c_family_profile(repo: Path, has_dockerfile: bool) -> ProjectRuntimeProfile:
    is_cpp = _has_suffix(repo, {".cpp", ".cc", ".cxx", ".hpp", ".hh", ".hxx"})
    ecosystem: Ecosystem = "cpp" if is_cpp else "c"
    extension = ".cpp" if is_cpp else ".c"
    if (repo / "CMakeLists.txt").is_file() or (repo / "build" / "CTestTestfile.cmake").is_file():
        runner: TestRunner = "ctest"
        command = (
            ["ctest", "--test-dir", "build", "--output-on-failure"]
            if (repo / "build").is_dir()
            else ["ctest", "--output-on-failure"]
        )
        framework = "cmake"
        package_manager = "cmake"
    else:
        runner = "make_test"
        command = ["make", "test"]
        framework = "make"
        package_manager = "make"
    return ProjectRuntimeProfile(
        ecosystem=ecosystem,
        test_runner=runner,
        verify_command=command,
        preferred_test_dir="tests",
        preferred_test_extension=extension,
        has_dockerfile=has_dockerfile,
        language="C++" if is_cpp else "C",
        framework=framework,
        package_manager=package_manager,
        preferred_test_filename=f"repro_test{extension}",
    )


def _swift_profile(repo: Path, has_dockerfile: bool) -> ProjectRuntimeProfile:
    manifest = _read_text(repo, "Package.swift")
    framework = _framework(manifest, (("vapor", "vapor"),))
    return ProjectRuntimeProfile(
        ecosystem="swift",
        test_runner="swift_test",
        verify_command=["swift", "test"],
        preferred_test_dir="Tests",
        preferred_test_extension=".swift",
        has_dockerfile=has_dockerfile,
        language="Swift",
        framework=framework,
        package_manager="swiftpm",
        preferred_test_filename="ReproTests.swift",
    )


def _elixir_profile(repo: Path, has_dockerfile: bool) -> ProjectRuntimeProfile:
    manifest = _read_text(repo, "mix.exs")
    framework = _framework(manifest, (("phoenix", "phoenix"),))
    return ProjectRuntimeProfile(
        ecosystem="elixir",
        test_runner="mix_test",
        verify_command=["mix", "test"],
        preferred_test_dir="test",
        preferred_test_extension=".exs",
        has_dockerfile=has_dockerfile,
        language="Elixir",
        framework=framework,
        package_manager="mix",
        preferred_test_filename="repro_test.exs",
    )


def _dart_profile(repo: Path, has_dockerfile: bool) -> ProjectRuntimeProfile:
    manifest = _read_text(repo, "pubspec.yaml")
    is_flutter = "flutter:" in manifest
    return ProjectRuntimeProfile(
        ecosystem="dart",
        test_runner="dart_test",
        verify_command=["flutter", "test"] if is_flutter else ["dart", "test"],
        preferred_test_dir="test",
        preferred_test_extension=".dart",
        has_dockerfile=has_dockerfile,
        language="Dart",
        framework="flutter" if is_flutter else "dart",
        package_manager="pub",
        preferred_test_filename="repro_test.dart",
    )


def _detect_base_profile(repo: Path, has_dockerfile: bool) -> ProjectRuntimeProfile:
    pkg = _read_package_json(repo)
    if pkg is not None:
        return _node_profile(repo, pkg, has_dockerfile)
    if (repo / "go.mod").is_file():
        return _go_profile(repo, has_dockerfile)
    if (repo / "Cargo.toml").is_file():
        return _rust_profile(repo, has_dockerfile)
    if _has_file(repo, "pom.xml", "build.gradle", "build.gradle.kts", "settings.gradle"):
        return _jvm_profile(repo, has_dockerfile)
    if _has_file(
        repo,
        "pyproject.toml",
        "requirements.txt",
        "setup.py",
        "setup.cfg",
        "Pipfile",
        "pytest.ini",
        "tox.ini",
    ) or _has_suffix(repo, {".py"}):
        return _python_profile(repo, has_dockerfile)
    if _has_file(repo, "Gemfile", "Rakefile", "config.ru") or _has_suffix(repo, {".rb"}):
        return _ruby_profile(repo, has_dockerfile)
    if _has_file(repo, "composer.json", "phpunit.xml", "phpunit.xml.dist") or _has_suffix(
        repo, {".php"}
    ):
        return _php_profile(repo, has_dockerfile)
    if (
        _has_file(repo, "global.json")
        or any(repo.glob("*.csproj"))
        or any(repo.glob("*.sln"))
        or _has_suffix(repo, {".cs", ".fs"})
    ):
        return _dotnet_profile(repo, has_dockerfile)
    if (repo / "Package.swift").is_file() or _has_suffix(repo, {".swift"}):
        return _swift_profile(repo, has_dockerfile)
    if (repo / "mix.exs").is_file():
        return _elixir_profile(repo, has_dockerfile)
    if (repo / "pubspec.yaml").is_file():
        return _dart_profile(repo, has_dockerfile)
    if _has_file(repo, "CMakeLists.txt", "Makefile") or _has_suffix(
        repo, {".c", ".cc", ".cpp", ".cxx", ".h", ".hpp"}
    ):
        return _c_family_profile(repo, has_dockerfile)
    return replace(
        _python_profile(repo, has_dockerfile),
        notes=("No supported project manifest was detected; defaulted to Python.",),
    )


def detect_project_runtime(
    repo_dir: str | Path,
    test_command_override: str | None = None,
) -> ProjectRuntimeProfile:
    """Inspect a cloned repository and choose a language-aware test profile."""
    repo = Path(repo_dir)
    has_dockerfile = _has_dockerfile(repo)
    profile = _detect_base_profile(repo, has_dockerfile)
    override_cmd = _parse_override_command(test_command_override)
    if override_cmd is None:
        return profile
    return replace(
        profile,
        test_runner="custom",
        verify_command=override_cmd,
        notes=(*profile.notes, "Using explicit project test command override."),
    )
