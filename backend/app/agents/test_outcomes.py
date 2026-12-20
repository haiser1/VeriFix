"""Structured test outcomes and baseline differential comparison.

Pytest suites are run with a JUnit XML report (``--junit-xml``), which the
sandbox copies back out. Comparing the unpatched baseline report with the
patched one separates pre-existing failures (a DB fixture that cannot run
offline, for example) from regressions the patch actually introduced.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any
from xml.etree import ElementTree

from app.sandbox.project_detector import ARTIFACT_DIR

REPORTS_DIR = f"{ARTIFACT_DIR}/reports"

# pytest exit codes that mean the run itself broke, not that tests failed.
_BROKEN_EXIT_CODES = frozenset({3, 4})
_BROKEN_OUTCOMES = frozenset({"failed", "error"})
_ANSI = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")
_SIG_NOISE = (
    re.compile(r"0x[0-9a-fA-F]+"),
    re.compile(r"\b\d+(?:\.\d+)?\s*(?:s|ms)\b"),
    re.compile(r"/tmp/[^\s:'\"]+"),
    re.compile(r"\bline \d+"),
    re.compile(r":\d+:"),
    re.compile(r"\b[0-9a-f]{8,}\b"),
    re.compile(r"\b\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}[^\s]*"),
)
_ERROR_CLASS = re.compile(r"\b([A-Z][A-Za-z0-9_.]*(?:Error|Exception))\b")
_MAX_CASES = 2000


def report_path(run_id: str, phase: str) -> str:
    """Sandbox-relative path of one JUnit report (one per phase)."""
    safe = re.sub(r"[^0-9a-zA-Z_-]", "", run_id)[:40] or "run"
    return f"{REPORTS_DIR}/{safe}-{phase}.xml"


def baseline_key(state: Mapping[str, Any], profile: Any) -> str:
    """Identify what a baseline measured, so a stale one is never reused.

    The key covers the repository, the exact commit and the test command, so a
    retry on a new commit (or a reconfigured command) captures a fresh baseline
    instead of reusing one produced on a different workspace.

    shortcut: the sandbox image digest is not part of the key; it is rebuilt
    from the same manifests, so a commit change already invalidates the
    baseline. Add it if images are ever rebuilt without a commit change.
    """
    return "|".join(
        (
            str(state.get("repo_url", "")),
            str(state.get("base_commit", "")),
            " ".join(profile.verify_command),
        )
    )


def baseline_is_current(state: Mapping[str, Any], profile: Any) -> bool:
    """True when the stored baseline still describes this repo, commit and command."""
    if not state.get("baseline_captured"):
        return False
    stored = str(state.get("baseline_key") or "")
    return not stored or stored == baseline_key(state, profile)


def junit_command(command: list[str], report: str) -> list[str] | None:
    """Return ``command`` plus a JUnit report flag, or None when unsupported."""
    if not any(part == "pytest" or part.endswith("/pytest") for part in command):
        return None
    return [*command, f"--junit-xml={report}"]


@dataclass(frozen=True)
class TestCase:
    node_id: str
    outcome: str
    signature: str = ""
    error_class: str = ""

    def to_state(self) -> dict[str, str]:
        return {
            "node_id": self.node_id,
            "outcome": self.outcome,
            "signature": self.signature,
            "error_class": self.error_class,
        }

    @classmethod
    def from_state(cls, value: Any) -> TestCase | None:
        if not isinstance(value, dict):
            return None
        node_id = str(value.get("node_id") or "")
        outcome = str(value.get("outcome") or "")
        if not node_id or outcome not in {"passed", "failed", "error", "skipped"}:
            return None
        return cls(
            node_id=node_id,
            outcome=outcome,
            signature=str(value.get("signature") or ""),
            error_class=str(value.get("error_class") or ""),
        )


@dataclass(frozen=True)
class SuiteReport:
    available: bool
    exit_code: int | None = None
    timed_out: bool = False
    cases: dict[str, TestCase] = field(default_factory=dict)
    reason: str = ""

    @classmethod
    def unavailable(cls, reason: str, *, exit_code: int | None = None) -> SuiteReport:
        return cls(available=False, exit_code=exit_code, reason=reason)

    def to_state(self) -> dict[str, Any]:
        return {
            "available": self.available,
            "exit_code": self.exit_code,
            "timed_out": self.timed_out,
            "reason": self.reason,
            "cases": [case.to_state() for case in self.cases.values()],
        }

    @classmethod
    def from_state(cls, value: Any) -> SuiteReport:
        if not isinstance(value, dict):
            return cls.unavailable("baseline_not_captured")
        cases: dict[str, TestCase] = {}
        for raw in value.get("cases") or []:
            case = TestCase.from_state(raw)
            if case is not None:
                cases[case.node_id] = case
        exit_code = value.get("exit_code")
        return cls(
            available=bool(value.get("available")),
            exit_code=int(exit_code) if isinstance(exit_code, int) else None,
            timed_out=bool(value.get("timed_out")),
            cases=cases,
            reason=str(value.get("reason") or ""),
        )


@dataclass
class SuiteDiff:
    new_regressions: list[str] = field(default_factory=list)
    pre_existing_failures: list[str] = field(default_factory=list)
    pre_existing_env_errors: list[str] = field(default_factory=list)
    fixed_existing_tests: list[str] = field(default_factory=list)
    unverified_due_to_sandbox: list[str] = field(default_factory=list)
    blocking_reasons: list[str] = field(default_factory=list)
    baseline_available: bool = False
    differential_supported: bool = True
    baseline_exit_code: int | None = None
    patched_exit_code: int | None = None

    @property
    def blocking(self) -> bool:
        return bool(self.new_regressions or self.blocking_reasons)

    @property
    def verified(self) -> bool:
        return self.baseline_available and self.differential_supported

    def to_state(self) -> dict[str, Any]:
        return {
            "new_regressions": sorted(self.new_regressions)[:100],
            "pre_existing_failures": sorted(self.pre_existing_failures)[:100],
            "pre_existing_env_errors": sorted(self.pre_existing_env_errors)[:100],
            "fixed_existing_tests": sorted(self.fixed_existing_tests)[:100],
            "unverified_due_to_sandbox": list(self.unverified_due_to_sandbox)[:10],
            "blocking_reasons": list(self.blocking_reasons)[:10],
            "baseline_available": self.baseline_available,
            "differential_supported": self.differential_supported,
            "baseline_exit_code": self.baseline_exit_code,
            "patched_exit_code": self.patched_exit_code,
            "new_regression_count": len(self.new_regressions),
            "pre_existing_failure_count": len(self.pre_existing_failures),
            "pre_existing_env_error_count": len(self.pre_existing_env_errors),
            "fixed_existing_test_count": len(self.fixed_existing_tests),
        }


def parse_junit(
    xml_text: str | None,
    *,
    exit_code: int | None,
    timed_out: bool,
) -> SuiteReport:
    """Parse one JUnit XML report into normalized test outcomes."""
    if timed_out:
        return SuiteReport.unavailable("timed_out", exit_code=exit_code)
    if not xml_text or not xml_text.strip():
        return SuiteReport.unavailable("report_missing", exit_code=exit_code)
    try:
        root = ElementTree.fromstring(xml_text)
    except ElementTree.ParseError:
        return SuiteReport.unavailable("report_unreadable", exit_code=exit_code)

    cases: dict[str, TestCase] = {}
    for element in root.iter("testcase"):
        if len(cases) >= _MAX_CASES:
            break
        case = _test_case(element)
        if case is not None:
            cases[case.node_id] = case
    if exit_code == 5:
        return SuiteReport.unavailable("no_tests_collected", exit_code=exit_code)
    if not cases:
        return SuiteReport.unavailable("report_empty", exit_code=exit_code)
    return SuiteReport(
        available=True,
        exit_code=exit_code,
        timed_out=False,
        cases=cases,
    )


def compare_suite(baseline: SuiteReport, patched: SuiteReport) -> SuiteDiff:
    """Diff two reports; anything unreadable stays explicitly unverified."""
    unsupported = "differential_unsupported"
    diff = SuiteDiff(
        baseline_available=baseline.available,
        differential_supported=unsupported not in {baseline.reason, patched.reason},
        baseline_exit_code=baseline.exit_code,
        patched_exit_code=patched.exit_code,
    )
    if not diff.differential_supported:
        return diff
    if not baseline.available:
        diff.unverified_due_to_sandbox.append(f"baseline:{baseline.reason or 'unavailable'}")
    if not patched.available:
        diff.unverified_due_to_sandbox.append(f"patched:{patched.reason or 'unavailable'}")
    if not (baseline.available and patched.available):
        return diff

    for node_id, after in patched.cases.items():
        before = baseline.cases.get(node_id)
        if after.outcome in _BROKEN_OUTCOMES:
            if before is None or before.outcome in {"passed", "skipped"}:
                diff.new_regressions.append(node_id)
            elif before.error_class != after.error_class:
                # Same test, materially different error: the patch broke it.
                diff.new_regressions.append(node_id)
            elif after.outcome == "error":
                diff.pre_existing_env_errors.append(node_id)
            else:
                diff.pre_existing_failures.append(node_id)
        elif (
            after.outcome == "passed" and before is not None and before.outcome in _BROKEN_OUTCOMES
        ):
            diff.fixed_existing_tests.append(node_id)

    if patched.exit_code in _BROKEN_EXIT_CODES and baseline.exit_code not in _BROKEN_EXIT_CODES:
        diff.blocking_reasons.append(
            f"pytest exit code {patched.exit_code} (interrupted or usage error) "
            f"was not present on the baseline"
        )
    return diff


def _test_case(element: ElementTree.Element) -> TestCase | None:
    name = (element.get("name") or "").strip()
    classname = (element.get("classname") or "").strip()
    node_id = f"{classname}::{name}" if classname else name
    if not node_id or node_id == "::":
        return None
    outcome = "passed"
    message = ""
    for child in element:
        tag = child.tag.lower()
        if tag in {"failure", "error", "skipped"}:
            # JUnit calls a failed test a "failure"; store the normalized name.
            outcome = "failed" if tag == "failure" else tag
            message = child.get("message") or (child.text or "")
            break
    return TestCase(
        node_id=node_id,
        outcome=outcome,
        signature=_signature(message),
        error_class=_error_class(message),
    )


def _signature(message: str) -> str:
    lines = _ANSI.sub("", message or "").strip().splitlines()
    first = lines[0] if lines else ""
    for pattern in _SIG_NOISE:
        first = pattern.sub("<n>", first)
    return " ".join(first.split())[:200]


def _error_class(message: str) -> str:
    match = _ERROR_CLASS.search(message or "")
    return match.group(1) if match else ""


async def run_suite(
    sandbox: Any,
    *,
    workspace: str,
    command: list[str],
    run_id: str,
    phase: str,
    labels: dict[str, str],
    include_node_modules: bool = False,
    timeout_seconds: int = 28,
) -> tuple[Any, SuiteReport]:
    """Run the full suite, asking for a JUnit report when the runner supports it."""
    report = report_path(run_id, phase)
    with_report = junit_command(list(command), report)
    result = await sandbox.run(
        workspace,
        with_report or list(command),
        timeout_seconds,
        labels,
        include_node_modules,
        [report] if with_report else [],
    )
    if with_report is None:
        suite = SuiteReport.unavailable("differential_unsupported", exit_code=result.exit_code)
    else:
        suite = parse_junit(
            result.artifacts.get(report),
            exit_code=result.exit_code,
            timed_out=result.timed_out,
        )
    return result, suite
