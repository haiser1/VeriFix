from __future__ import annotations

from pathlib import Path

import pytest

from app.agents.prompts import runtime_profile_prompt
from app.sandbox.project_detector import detect_project_runtime


def _write(root: Path, name: str, content: str = "") -> None:
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")


def test_detects_python_fastapi(tmp_path: Path) -> None:
    _write(
        tmp_path,
        "pyproject.toml",
        "[project]\nname = 'orders'\ndependencies = ['fastapi>=0.115', 'pytest>=8']\n",
    )

    profile = detect_project_runtime(tmp_path)

    assert profile.ecosystem == "python"
    assert profile.language == "Python"
    assert profile.framework == "fastapi"
    assert profile.test_runner == "pytest"
    assert profile.verify_command == ["python", "-m", "pytest", "-q", "--tb=short"]
    assert profile.preferred_test_path == "tests/test_repro.py"


def test_detects_typescript_nuxt_vitest(tmp_path: Path) -> None:
    _write(
        tmp_path,
        "package.json",
        """{
  "scripts": {"test": "vitest run"},
  "devDependencies": {"typescript": "^5", "vitest": "^2", "nuxt": "^3"}
}""",
    )
    _write(tmp_path, "pnpm-lock.yaml", "")

    profile = detect_project_runtime(tmp_path)

    assert profile.ecosystem == "typescript"
    assert profile.test_runner == "vitest"
    assert profile.is_nuxt is True
    assert profile.framework == "nuxt"
    assert profile.package_manager == "pnpm"
    assert profile.preferred_test_path == "tests/repro.test.ts"
    assert profile.repro_command(profile.preferred_test_path) == [
        "npx",
        "--no-install",
        "vitest",
        "run",
        "tests/repro.test.ts",
    ]


def test_detects_go(tmp_path: Path) -> None:
    _write(
        tmp_path,
        "go.mod",
        "module example.com/orders\n\ngo 1.22\n\nrequire github.com/gin-gonic/gin v1.10.0\n",
    )

    profile = detect_project_runtime(tmp_path)

    assert profile.ecosystem == "go"
    assert profile.language == "Go"
    assert profile.framework == "gin"
    assert profile.test_runner == "go_test"
    assert profile.verify_command == ["go", "test", "./..."]
    assert profile.preferred_test_path == "repro_test.go"
    assert profile.repro_command("repro_test.go") == ["go", "test", "./..."]


def test_detects_rust_axum(tmp_path: Path) -> None:
    _write(
        tmp_path,
        "Cargo.toml",
        "[package]\nname = 'orders'\n\n[dependencies]\naxum = '0.8'\n",
    )

    profile = detect_project_runtime(tmp_path)

    assert profile.ecosystem == "rust"
    assert profile.framework == "axum"
    assert profile.test_runner == "cargo_test"
    assert profile.preferred_test_path == "tests/repro.rs"
    assert profile.repro_command("tests/repro.rs") == [
        "cargo",
        "test",
        "--quiet",
        "--test",
        "repro",
    ]


def test_detects_maven_java_spring(tmp_path: Path) -> None:
    _write(
        tmp_path,
        "pom.xml",
        "<project><dependencies><dependency>"
        "<artifactId>spring-boot-starter-web</artifactId>"
        "</dependency></dependencies></project>",
    )

    profile = detect_project_runtime(tmp_path)

    assert profile.ecosystem == "java"
    assert profile.language == "Java"
    assert profile.framework == "spring-boot"
    assert profile.test_runner == "maven_test"
    assert profile.preferred_test_path == "src/test/java/ReproTest.java"
    assert profile.verify_command == ["mvn", "-q", "test"]


def test_detects_gradle_kotlin(tmp_path: Path) -> None:
    _write(tmp_path, "build.gradle.kts", "plugins { kotlin(\"jvm\") }")
    _write(tmp_path, "src/main/kotlin/App.kt", "fun main() = Unit\n")

    profile = detect_project_runtime(tmp_path)

    assert profile.ecosystem == "kotlin"
    assert profile.language == "Kotlin"
    assert profile.test_runner == "gradle_test"
    assert profile.preferred_test_path == "src/test/kotlin/ReproTest.kt"


def test_detects_ruby_rspec_rails(tmp_path: Path) -> None:
    _write(tmp_path, "Gemfile", "source 'https://rubygems.org'\ngem 'rails'\ngem 'rspec'\n")
    (tmp_path / "spec").mkdir()

    profile = detect_project_runtime(tmp_path)

    assert profile.ecosystem == "ruby"
    assert profile.framework == "rails"
    assert profile.test_runner == "rspec"
    assert profile.package_manager == "bundler"
    assert profile.preferred_test_path == "spec/repro_spec.rb"


def test_detects_php_composer_phpunit(tmp_path: Path) -> None:
    _write(
        tmp_path,
        "composer.json",
        '{"require": {"laravel/framework": "^11"}, "require-dev": {"phpunit/phpunit": "^11"}}',
    )

    profile = detect_project_runtime(tmp_path)

    assert profile.ecosystem == "php"
    assert profile.framework == "laravel"
    assert profile.test_runner == "phpunit"
    assert profile.preferred_test_path == "tests/ReproTest.php"


def test_detects_dotnet_xunit(tmp_path: Path) -> None:
    _write(
        tmp_path,
        "Orders.Tests.csproj",
        "<Project><ItemGroup>"
        '<PackageReference Include="xunit" Version="2.9.0" />'
        "</ItemGroup></Project>",
    )

    profile = detect_project_runtime(tmp_path)

    assert profile.ecosystem == "dotnet"
    assert profile.language == "C#"
    assert profile.framework == "xunit"
    assert profile.test_runner == "dotnet_test"
    assert profile.preferred_test_path == "tests/ReproTests.cs"


def test_detects_cpp_cmake(tmp_path: Path) -> None:
    _write(tmp_path, "CMakeLists.txt", "project(orders)\nenable_testing()\n")
    _write(tmp_path, "src/main.cpp", "int main() { return 0; }\n")

    profile = detect_project_runtime(tmp_path)

    assert profile.ecosystem == "cpp"
    assert profile.language == "C++"
    assert profile.test_runner == "ctest"
    assert profile.preferred_test_path == "tests/repro_test.cpp"


def test_detects_swift_elixir_and_dart(tmp_path: Path) -> None:
    swift_dir = tmp_path / "swift"
    _write(swift_dir, "Package.swift", "// swift-tools-version: 5.9\n")
    assert detect_project_runtime(swift_dir).test_runner == "swift_test"
    assert detect_project_runtime(swift_dir).preferred_test_path == "Tests/ReproTests.swift"

    elixir_dir = tmp_path / "elixir"
    _write(elixir_dir, "mix.exs", "defmodule Orders.MixProject do\nend\n")
    assert detect_project_runtime(elixir_dir).test_runner == "mix_test"
    assert detect_project_runtime(elixir_dir).preferred_test_path == "test/repro_test.exs"

    dart_dir = tmp_path / "dart"
    _write(dart_dir, "pubspec.yaml", "name: orders\n")
    assert detect_project_runtime(dart_dir).test_runner == "dart_test"
    assert detect_project_runtime(dart_dir).preferred_test_path == "test/repro_test.dart"


def test_custom_command_override_keeps_detected_language(tmp_path: Path) -> None:
    _write(tmp_path, "go.mod", "module example.com/orders\n")

    profile = detect_project_runtime(
        tmp_path, "go test ./... -run TestRepro -count=1"
    )

    assert profile.ecosystem == "go"
    assert profile.test_runner == "custom"
    assert profile.verify_command == [
        "go",
        "test",
        "./...",
        "-run",
        "TestRepro",
        "-count=1",
    ]
    assert profile.repro_command("repro_test.go") == profile.verify_command


def test_invalid_override_is_ignored(tmp_path: Path) -> None:
    _write(tmp_path, "pyproject.toml", "[project]\nname = 'orders'\n")

    profile = detect_project_runtime(tmp_path, "pytest && rm -rf /")

    assert profile.test_runner == "pytest"
    assert profile.verify_command == ["python", "-m", "pytest", "-q", "--tb=short"]


def test_runtime_profile_prompt_is_language_aware(tmp_path: Path) -> None:
    _write(tmp_path, "go.mod", "module example.com/orders\n")

    prompt = runtime_profile_prompt(detect_project_runtime(tmp_path))

    assert "Language: Go (go)" in prompt
    assert "Test runner: go_test" in prompt
    assert "Verification command: go test ./..." in prompt
    assert "repro_test.go" in prompt
    assert "do not switch to another ecosystem" in prompt
    assert "Do not install dependencies" in prompt


@pytest.mark.parametrize(
    ("manifest", "expected"),
    [
        ("pyproject.toml", "python"),
        ("go.mod", "go"),
        ("Cargo.toml", "rust"),
        ("Gemfile", "ruby"),
        ("composer.json", "php"),
        ("Package.swift", "swift"),
        ("mix.exs", "elixir"),
        ("pubspec.yaml", "dart"),
    ],
)
def test_manifest_detection_matrix(
    tmp_path: Path,
    manifest: str,
    expected: str,
) -> None:
    _write(tmp_path, manifest, "")

    assert detect_project_runtime(tmp_path).ecosystem == expected
