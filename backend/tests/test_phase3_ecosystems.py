from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from app.sandbox.project_detector import detect_project_runtime
from app.sandbox.runner import SandboxRunner

pytestmark = pytest.mark.integration

FIXTURES = Path(__file__).parent / "fixtures" / "ecosystems"

CASES = (
    (
        "node",
        None,
        "app/orders.js",
        "function total(unitPrice, quantity) {\n"
        "  return unitPrice * quantity;\n"
        "}\n\n"
        "module.exports = { total };\n",
        "npm_test",
    ),
    (
        "go",
        None,
        "orders.go",
        "package orders\n\n"
        "func Total(unitPrice int, quantity int) int {\n"
        "\treturn unitPrice * quantity\n"
        "}\n",
        "go_test",
    ),
    (
        "rust",
        None,
        "src/lib.rs",
        "pub fn total(unit_price: i32, quantity: i32) -> i32 {\n    unit_price * quantity\n}\n",
        "cargo_test",
    ),
    (
        "java",
        "./run-tests.sh",
        "src/Orders.java",
        "public final class Orders {\n"
        "    private Orders() {}\n\n"
        "    public static int total(int unitPrice, int quantity) {\n"
        "        return unitPrice * quantity;\n"
        "    }\n"
        "}\n",
        "custom",
    ),
)


@pytest.mark.parametrize(
    ("fixture", "override", "fixed_file", "fixed_source", "runner"),
    CASES,
)
def test_ecosystem_reproduction_fails_then_passes(
    ecosystem_runners: dict[str, SandboxRunner],
    tmp_path: Path,
    fixture: str,
    override: str | None,
    fixed_file: str,
    fixed_source: str,
    runner: str,
) -> None:
    repo = tmp_path / fixture
    shutil.copytree(FIXTURES / fixture, repo)
    if fixture == "java":
        (repo / "run-tests.sh").chmod(0o755)

    profile = detect_project_runtime(repo, override)
    assert profile.test_runner == runner

    sandbox_runner = ecosystem_runners[fixture]
    failed = sandbox_runner.run(
        repo,
        profile.verify_command,
        timeout_seconds=30,
        labels={"test": f"ecosystem-{fixture}-before"},
    )
    assert failed.timed_out is False
    assert failed.exit_code != 0

    (repo / fixed_file).write_text(fixed_source, encoding="utf-8")
    passed = sandbox_runner.run(
        repo,
        profile.verify_command,
        timeout_seconds=30,
        labels={"test": f"ecosystem-{fixture}-after"},
    )
    assert passed.timed_out is False
    assert passed.exit_code == 0, passed.stderr or passed.stdout
