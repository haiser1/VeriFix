"""Baseline differential verification: pre-existing failures vs regressions."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from app.agents.common import AgentServices
from app.agents.models import PatchPlan, RootCauseHypothesis
from app.agents.patcher import PatcherAgent
from app.agents.test_outcomes import (
    SuiteReport,
    baseline_is_current,
    baseline_key,
    compare_suite,
    junit_command,
    parse_junit,
    report_path,
)
from app.agents.verifier import VerifierAgent
from app.orchestrator.state import IncidentState
from app.sandbox.project_detector import detect_project_runtime
from app.tools.git_ops import GitOps
from tests.helpers_phase3 import (
    FakeLLM,
    FakeSandbox,
    RecordingPublisher,
    diff_for,
    fake_config,
    make_repo,
    phase3_settings,
    sandbox_result,
)

_DB_ERROR = "ValueError: invalid literal for int() with base 10: 'None'"


def _junit(*cases: tuple[str, str, str]) -> str:
    """Build a JUnit report from (classname, name, outcome) triples."""
    body = []
    for classname, name, outcome in cases:
        inner = ""
        if outcome == "error":
            inner = (
                f'<error message="failed on setup with &quot;{_DB_ERROR}&quot;">'
                f"{_DB_ERROR}</error>"
            )
        elif outcome == "failure":
            inner = '<failure message="assert 1 == 2">E   assert 1 == 2</failure>'
        elif outcome == "skipped":
            inner = '<skipped message="skip"/>'
        body.append(
            f'<testcase classname="{classname}" name="{name}" time="0.001">{inner}</testcase>'
        )
    return (
        '<?xml version="1.0" encoding="utf-8"?><testsuites><testsuite name="pytest">'
        + "".join(body)
        + "</testsuite></testsuites>"
    )


def _report(xml: str, exit_code: int) -> SuiteReport:
    return parse_junit(xml, exit_code=exit_code, timed_out=False)


def _services(tmp_path: Path, sandbox: FakeSandbox, llm: FakeLLM | None = None) -> AgentServices:
    settings = phase3_settings(tmp_path)
    return AgentServices(
        settings=settings,
        config=fake_config(),
        llm=llm or FakeLLM([]),
        publisher=RecordingPublisher(),
        git=GitOps(settings),
        sandbox=sandbox,
    )


def test_same_baseline_env_errors_are_not_regressions() -> None:
    cases = tuple(("tests.test_api", f"test_{index}", "error") for index in range(21))
    baseline = _report(_junit(*cases), exit_code=1)
    patched = _report(_junit(*cases), exit_code=1)

    diff = compare_suite(baseline, patched)

    assert diff.new_regressions == []
    assert len(diff.pre_existing_env_errors) == 21
    assert diff.pre_existing_failures == []
    assert diff.blocking is False
    assert diff.verified is True


def test_passing_test_that_fails_after_patch_is_a_regression() -> None:
    baseline = _report(_junit(("tests.test_a", "test_ok", "passed")), exit_code=0)
    patched = _report(_junit(("tests.test_a", "test_ok", "failure")), exit_code=1)

    diff = compare_suite(baseline, patched)

    assert diff.new_regressions == ["tests.test_a::test_ok"]
    assert diff.blocking is True


def test_skipped_test_that_now_errors_is_a_regression() -> None:
    baseline = _report(_junit(("tests.test_a", "test_slow", "skipped")), exit_code=0)
    patched = _report(_junit(("tests.test_a", "test_slow", "error")), exit_code=1)

    assert compare_suite(baseline, patched).new_regressions == ["tests.test_a::test_slow"]


def test_changed_error_class_on_a_pre_existing_failure_is_a_regression() -> None:
    baseline = _report(
        _junit(("tests.test_a", "test_db", "error")),
        exit_code=1,
    )
    patched = parse_junit(
        '<?xml version="1.0"?><testsuites><testsuite><testcase '
        'classname="tests.test_a" name="test_db">'
        '<error message="SyntaxError: invalid syntax">SyntaxError</error>'
        "</testcase></testsuite></testsuites>",
        exit_code=1,
        timed_out=False,
    )

    diff = compare_suite(baseline, patched)

    assert diff.new_regressions == ["tests.test_a::test_db"]
    assert diff.pre_existing_env_errors == []


def test_fixed_existing_test_is_reported_informationally() -> None:
    baseline = _report(_junit(("tests.test_a", "test_bug", "failure")), exit_code=1)
    patched = _report(_junit(("tests.test_a", "test_bug", "passed")), exit_code=0)

    diff = compare_suite(baseline, patched)

    assert diff.fixed_existing_tests == ["tests.test_a::test_bug"]
    assert diff.new_regressions == []
    assert diff.blocking is False


def test_new_collection_error_exit_code_is_blocking() -> None:
    baseline = _report(_junit(("tests.test_a", "test_ok", "passed")), exit_code=0)
    patched = _report(_junit(("tests.test_b", "test_broken", "error")), exit_code=4)

    diff = compare_suite(baseline, patched)

    assert diff.blocking is True
    assert any("exit code 4" in reason for reason in diff.blocking_reasons)


def test_no_tests_collected_baseline_is_unavailable() -> None:
    baseline = parse_junit(_junit(), exit_code=5, timed_out=False)
    patched = _report(_junit(("tests.test_a", "test_ok", "passed")), exit_code=0)

    diff = compare_suite(baseline, patched)

    assert baseline.available is False
    assert baseline.reason == "no_tests_collected"
    assert diff.new_regressions == []
    assert diff.unverified_due_to_sandbox


def test_missing_or_corrupt_reports_stay_unverified() -> None:
    good = _report(_junit(("tests.test_a", "test_ok", "passed")), exit_code=0)

    assert parse_junit(None, exit_code=0, timed_out=False).reason == "report_missing"
    assert parse_junit("   ", exit_code=0, timed_out=False).reason == "report_missing"
    assert parse_junit("<testsuite", exit_code=0, timed_out=False).reason == "report_unreadable"
    assert parse_junit(good_xml(), exit_code=0, timed_out=True).reason == "timed_out"

    diff = compare_suite(parse_junit(None, exit_code=1, timed_out=False), good)
    assert diff.baseline_available is False
    assert diff.unverified_due_to_sandbox
    assert diff.new_regressions == []


def good_xml() -> str:
    return _junit(("tests.test_a", "test_ok", "passed"))


def test_junit_command_only_applies_to_pytest() -> None:
    assert junit_command(["python", "-m", "pytest", "-q"], "r.xml") == [
        "python",
        "-m",
        "pytest",
        "-q",
        "--junit-xml=r.xml",
    ]
    assert junit_command(["go", "test", "./..."], "r.xml") is None
    assert junit_command(["npx", "--no-install", "vitest", "run"], "r.xml") is None


def test_non_pytest_runner_reports_differential_unsupported() -> None:
    report = SuiteReport.unavailable("differential_unsupported", exit_code=0)

    diff = compare_suite(report, report)

    assert diff.differential_supported is False
    assert diff.new_regressions == []
    assert diff.blocking is False


def test_report_paths_are_isolated_and_phase_specific() -> None:
    baseline = report_path("run-1", "baseline")
    verifier = report_path("run-1", "verifier")

    assert baseline.startswith(".verifix/reports/")
    assert baseline != verifier
    assert report_path("../../etc", "baseline").startswith(".verifix/reports/")


def test_baseline_key_tracks_commit_and_command(tmp_path: Path) -> None:
    (tmp_path / "requirements.txt").write_text("pytest\n", encoding="utf-8")
    profile = detect_project_runtime(tmp_path)
    state: dict[str, Any] = {"repo_url": "acme/widgets", "base_commit": "abc123"}

    key = baseline_key(state, profile)

    assert baseline_is_current({**state, "baseline_captured": True, "baseline_key": key}, profile)
    assert not baseline_is_current(
        {**state, "base_commit": "def456", "baseline_captured": True, "baseline_key": key},
        profile,
    )
    assert not baseline_is_current({**state, "baseline_captured": False}, profile)


@pytest.mark.asyncio
async def test_verifier_allows_patch_when_only_baseline_errors_remain(
    tmp_path: Path,
) -> None:
    repo = make_repo(tmp_path)
    cases = tuple(("tests.test_api", f"test_{index}", "error") for index in range(21))
    baseline = parse_junit(_junit(*cases), exit_code=1, timed_out=False)
    patched_xml = _junit(*cases)
    sandbox = FakeSandbox(
        [
            sandbox_result(
                1,
                stdout="21 errors",
                artifacts={report_path("run-1", "verifier"): patched_xml},
            )
        ]
    )
    agent = VerifierAgent(_services(tmp_path, sandbox))
    state: IncidentState = {
        "incident_id": "incident-1",
        "run_id": "run-1",
        "repo_path": str(repo),
        "patch_diff": "diff --git a/x b/x",
        "attempt_count": 1,
        "max_attempts": 3,
        "baseline_captured": True,
        "baseline_suite": baseline.to_state(),
    }

    update = await agent(state)

    assert update["test_passed"] is True
    assert update["verification_verified"] is False
    assert update["suite_diff"]["new_regression_count"] == 0
    assert update["suite_diff"]["pre_existing_env_error_count"] == 21
    summary = str(update["verification_summary"])
    assert "21 pre-existing environment error(s)" in summary
    assert "not fully verified" in summary
    assert "All sandbox tests passed" not in summary


@pytest.mark.asyncio
async def test_verifier_rejects_new_regression(tmp_path: Path) -> None:
    repo = make_repo(tmp_path)
    baseline = parse_junit(
        _junit(("tests.test_a", "test_ok", "passed")), exit_code=0, timed_out=False
    )
    sandbox = FakeSandbox(
        [
            sandbox_result(
                1,
                stdout="FAILED tests/test_a.py::test_ok",
                artifacts={
                    report_path("run-1", "verifier"): _junit(
                        ("tests.test_a", "test_ok", "failure")
                    )
                },
            )
        ]
    )
    agent = VerifierAgent(_services(tmp_path, sandbox))
    state: IncidentState = {
        "incident_id": "incident-1",
        "run_id": "run-1",
        "repo_path": str(repo),
        "patch_diff": "diff --git a/x b/x",
        "attempt_count": 1,
        "max_attempts": 3,
        "baseline_captured": True,
        "baseline_suite": baseline.to_state(),
    }

    update = await agent(state)

    assert update["test_passed"] is False
    assert update["status"] == "patching"
    assert "tests.test_a::test_ok" in str(update["last_stderr"])
    assert update["suite_diff"]["new_regression_count"] == 1


@pytest.mark.asyncio
async def test_verifier_never_reports_green_without_a_baseline(tmp_path: Path) -> None:
    repo = make_repo(tmp_path)
    sandbox = FakeSandbox(
        [
            sandbox_result(
                0,
                stdout="3 passed",
                artifacts={
                    report_path("run-1", "verifier"): _junit(
                        ("tests.test_a", "test_ok", "passed")
                    )
                },
            )
        ]
    )
    agent = VerifierAgent(_services(tmp_path, sandbox))
    state: IncidentState = {
        "incident_id": "incident-1",
        "run_id": "run-1",
        "repo_path": str(repo),
        "patch_diff": "diff --git a/x b/x",
        "attempt_count": 1,
        "max_attempts": 3,
    }

    update = await agent(state)

    assert update["test_passed"] is True
    assert update["verification_verified"] is False
    assert "baseline" in str(update["verification_summary"])


@pytest.mark.asyncio
async def test_patcher_recaptures_baseline_when_commit_changes(tmp_path: Path) -> None:
    repo = make_repo(tmp_path)
    original = (repo / "app" / "orders.py").read_text(encoding="utf-8")
    app_patch = diff_for(
        repo, {"app/orders.py": original.replace("code = promo", "code = promo or {}")}
    )
    llm = FakeLLM([PatchPlan(diff=app_patch, summary="fix", confidence=0.9)])
    sandbox = FakeSandbox([sandbox_result(0, stdout="3 passed")])
    agent = PatcherAgent(_services(tmp_path, sandbox, llm))
    (tmp_path / "requirements.txt").write_text("pytest\n", encoding="utf-8")
    profile = detect_project_runtime(repo)
    stale_state: IncidentState = {
        "incident_id": "incident-1",
        "repo_path": str(repo),
        "repo_url": "acme/widgets",
        "base_commit": "abc123",
        "root_cause_hypothesis": RootCauseHypothesis(
            summary="Missing promo crashes",
            root_cause="promo is None",
            fix_strategy="default the promo",
            expected_failure_signature="KeyError: 'code'",
            suspected_files=["app/orders.py"],
            confidence=0.8,
        ).model_dump(),
        "attempt_count": 0,
        "max_attempts": 3,
        "baseline_captured": True,
        "baseline_key": baseline_key(
            {"repo_url": "acme/widgets", "base_commit": "old"}, profile
        ),
    }

    update = await agent(stale_state)

    assert len(sandbox.calls) == 1
    assert sandbox.calls[0]["labels"]["phase"] == "baseline"
    assert update["baseline_key"] == baseline_key(stale_state, profile)
