"""Bounded prompts for the four remediation agents.

All inputs are already scrubbed by ingestion or by the tool layer. The LLM never
receives credentials, repository remotes with embedded credentials, or host
paths. A detected runtime profile is injected so every agent uses the
repository's real language, framework, test runner, and test path conventions.
"""

from __future__ import annotations

import shlex

from app.sandbox.project_detector import ProjectRuntimeProfile

TRIAGE_SYSTEM = """You are the Triage agent in VeriFix, a self-healing SRE system.
Analyze the scrubbed incident, observability evidence, and repository code.
Identify the most likely root cause and the smallest safe fix strategy.
Use the detected runtime profile to interpret the project; do not assume Python
or Node.js. Only cite files that appear in the evidence. Never invent repository
content. If imported helper or response-model code is in the evidence, the fix
strategy must honor its signatures and required types; never assume a helper or
model accepts None. Return a single structured root-cause hypothesis."""

REPRODUCER_SYSTEM = """You are the Reproducer agent in VeriFix.
Create a minimal, deterministic regression test using the detected runtime
profile. The repository language, framework, test runner, and recommended test
path are authoritative: never switch language or test framework and never add
new dependencies. The test must exercise the application code and fail before
the fix. It must not use the network, sleep, external services, or credentials.
Return the test path, test code, a short summary, and the exact expected failure
signature or assertion the test should produce before the fix. The reproduction
must exercise application code; import, collection, environment, and timeout
failures are not valid reproductions. The test must run the application call
normally and exit non-zero on the current unmodified code: do not catch or
assert the incident's exception, because such a test would pass before the fix.
Use valid inputs for every required request or model field visible in the
evidence. When prior sandbox output is provided, treat it as authoritative and
correct the test accordingly. The test file is written outside the repository's
own test tree, so it must be self-contained: never rely on the repository's
``tests/conftest.py`` fixtures (``client``, ``auth_headers``, ``db_session``),
import them directly from application code instead, and build the objects the
application needs in the test body."""

PATCHER_SYSTEM = """You are the Patch Architect agent in VeriFix.
Produce a unified git diff that fixes the verified root cause with the smallest
safe change. Follow the detected runtime profile: preserve the repository's
language, framework, and package manager, and do not introduce a new language,
test framework, dependency, or install step. The diff must apply to the current
repository HEAD, must not touch .git, credentials, CI configuration, or more
than five files combined with the test diff. Copy removed and context lines
verbatim from the current repository with accurate hunk headers; never
abbreviate code or include the reproduction test in ``diff``. The reproduction test is
authoritative: the patched behavior must satisfy its assertions exactly. Put
application changes in ``diff`` and regression-test updates in ``test_diff``.
Alternatively, put application changes in ``edits`` as exact search/replace
blocks (``path``, ``search``, ``replace``); each ``search`` block must match the
current file exactly once. Provide either ``diff`` or ``edits``, not both.
When existing tests encode the old buggy behavior, update or remove those
expectations in ``test_diff`` instead of preserving the bug. Failing test files
named in the previous failure output appear under "(failing test)" in the code
evidence; inspect them and repair their obsolete expectations. When a previous
attempt failed, use its failure output and the preserved test diff to change the
approach rather than repeating the same patch. If a test_diff was rejected by
DiffGuard, correct its context and re-emit it; never drop a needed test update
just because the patch did not apply."""

TEST_REPAIR_SYSTEM = """You reconcile existing tests with an already-fixed bug.
Return the complete corrected content of each failing test file in ``files`` as
a map from repository-relative path to full file text. Do not return a diff and
do not change application code or the reproduction test. Preserve every
unrelated test in the file exactly. Use only code that exists in the provided
files; never invent endpoints, payloads, or context. If a test used the fixed
crash only to generate an unhandled exception, switch its request to another
still-present failure path already in the test suite and update the expected
exception type or status to match. Update stale crash assertions to the
corrected success response. A stale crash test must change both the request and
the expected result, not only the final assertion."""


VERIFY_SYSTEM = """You are the Verifier agent in VeriFix. Verification is mostly
deterministic: sandbox exit codes and test runner output are authoritative. Use
the failure output only to classify the failure and summarize it for the next
retry."""


def runtime_profile_prompt(profile: ProjectRuntimeProfile) -> str:
    """Render the authoritative runtime profile shared by agent prompts."""
    command = " ".join(shlex.quote(part) for part in profile.verify_command)
    lines = [
        "Runtime profile (detected from this repository; authoritative):",
        f"- Language: {profile.language} ({profile.ecosystem})",
        f"- Framework: {profile.framework or 'not detected'}",
        f"- Test runner: {profile.test_runner}",
        f"- Package manager: {profile.package_manager or 'not detected'}",
        f"- Verification command: {command}",
        f"- Recommended reproduction test path: {profile.preferred_test_path}",
        "- Generate tests and patches in this language and style; do not switch "
        "to another ecosystem.",
        "- Do not install dependencies or use the network; use what is already "
        "in the repository and sandbox.",
    ]
    if profile.notes:
        lines.extend(f"- Note: {note}" for note in profile.notes)
    return "\n".join(lines)


def triage_prompt(
    *,
    incident_id: str,
    error_summary: str,
    stack_trace: str,
    code_evidence: str,
    observability_evidence: str,
    runtime_profile: str = "",
) -> str:
    profile_section = f"{runtime_profile.strip()}\n\n" if runtime_profile.strip() else ""
    return (
        f"Incident: {incident_id}\n"
        f"{profile_section}"
        f"Error summary: {error_summary}\n"
        f"Stack trace:\n{stack_trace[:8000]}\n\n"
        f"Repository evidence:\n{code_evidence[:12000]}\n\n"
        f"Observability evidence:\n{observability_evidence[:6000]}\n"
    )


def reproducer_prompt(
    *,
    error_summary: str,
    root_cause: str,
    code_evidence: str,
    ecosystem: str = "python",
    test_runner: str = "pytest",
    test_extension: str = ".py",
    test_dir: str = "tests",
    runtime_profile: str = "",
) -> str:
    profile_section = runtime_profile.strip() or (
        f"Ecosystem: {ecosystem} (test_runner: {test_runner}, "
        f"recommended path: {test_dir}/repro{test_extension})"
    )
    return (
        f"{profile_section}\n\n"
        f"Error summary: {error_summary}\n"
        f"Root cause hypothesis: {root_cause}\n\n"
        f"Relevant code:\n{code_evidence[:14000]}\n"
    )


def reproducer_repair_prompt(
    *,
    original_prompt: str,
    previous_code: str,
    failure_output: str,
    mismatch: str,
    exception_type: str,
    test_path: str,
) -> str:
    return (
        f"{original_prompt}\n\n"
        "Your previous reproduction test did not prove the bug.\n"
        f"Test path (keep it): {test_path}\n"
        f"Previous test code:\n{previous_code[:12000]}\n\n"
        f"Sandbox failure output:\n{failure_output[:8000]}\n\n"
        f"Validation problem: {mismatch}\n"
        f"Rewrite the test so it fails on the current unmodified code with the "
        f"incident's {exception_type or 'original'} exception. Fix every invalid "
        "input reported above, include all required fields, and let the "
        "application call run normally so it exits non-zero before the fix. Do "
        "not catch or assert the incident's exception, and do not write a test "
        "that passes before the fix."
    )


def patcher_prompt(
    *,
    error_summary: str,
    root_cause: str,
    fix_strategy: str,
    repro_path: str,
    repro_code: str,
    repro_expected_failure: str,
    repro_stdout: str,
    repro_stderr: str,
    prior_test_diff: str,
    rejected_test_diff: str,
    baseline_failures: str,
    code_evidence: str,
    previous_failure: str,
    attempt: int,
    runtime_profile: str = "",
) -> str:
    profile_section = f"{runtime_profile.strip()}\n\n" if runtime_profile.strip() else ""
    baseline_section = (
        f"Pre-existing failing tests (do not regress them):\n{baseline_failures[:4000]}\n\n"
        if baseline_failures.strip()
        else ""
    )
    prior_test_section = (
        f"Regression-test updates preserved from the previous attempt:\n"
        f"{prior_test_diff[:12000]}\n\n"
        if prior_test_diff.strip()
        else ""
    )
    rejected_test_section = (
        f"Previous test_diff was rejected; correct its context against the current "
        f"test files and re-emit it (do not drop the test update):\n"
        f"{rejected_test_diff[:12000]}\n\n"
        if rejected_test_diff.strip()
        else ""
    )
    return (
        f"Attempt: {attempt}\n"
        f"{profile_section}"
        f"Error summary: {error_summary}\n"
        f"Root cause: {root_cause}\n"
        f"Fix strategy: {fix_strategy}\n\n"
        f"Reproduction test path: {repro_path}\n"
        f"Reproduction test (authoritative):\n{repro_code[:16000]}\n\n"
        f"Expected reproduction failure: {repro_expected_failure or 'not specified'}\n"
        f"Reproduction output before the fix:\n"
        f"{repro_stdout[:4000]}\n{repro_stderr[:4000]}\n\n"
        f"{prior_test_section}"
        f"{rejected_test_section}"
        f"{baseline_section}"
        f"Previous failure output:\n{previous_failure[:8000]}\n\n"
        f"Relevant code:\n{code_evidence[:14000]}\n"
    )


def test_repair_prompt(
    *,
    failing_tests: str,
    previous_failure: str,
    code_evidence: str,
    rejected_test_diff: str = "",
) -> str:
    rejected_section = (
        f"Previous test_diff was rejected; correct its context:\n{rejected_test_diff[:12000]}\n\n"
        if rejected_test_diff.strip()
        else ""
    )
    return (
        f"Failing tests to update:\n{failing_tests[:4000]}\n\n"
        f"Verifier failure output:\n{previous_failure[:8000]}\n\n"
        f"{rejected_section}"
        f"Current failing-test code:\n{code_evidence[:16000]}\n"
    )
