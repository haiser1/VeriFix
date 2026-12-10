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
content. Return a single structured root-cause hypothesis."""

REPRODUCER_SYSTEM = """You are the Reproducer agent in VeriFix.
Create a minimal, deterministic regression test using the detected runtime
profile. The repository language, framework, test runner, and recommended test
path are authoritative: never switch language or test framework and never add
new dependencies. The test must exercise the application code and fail before
the fix. It must not use the network, sleep, external services, or credentials.
Return the test path, test code, a short summary, and the exact expected failure
signature or assertion the test should produce before the fix. The reproduction
must exercise application code; import, collection, environment, and timeout
failures are not valid reproductions."""

PATCHER_SYSTEM = """You are the Patch Architect agent in VeriFix.
Produce a unified git diff that fixes the verified root cause with the smallest
safe change. Follow the detected runtime profile: preserve the repository's
language, framework, and package manager, and do not introduce a new language,
test framework, dependency, or install step. The diff must apply to the current
repository HEAD, must not touch .git, credentials, CI configuration, or more
than five files combined with the test diff. The reproduction test is
authoritative: the patched behavior must satisfy its assertions exactly. Put
application changes in ``diff`` and regression-test updates in ``test_diff``.
When existing tests encode the old buggy behavior, update or remove those
expectations in ``test_diff`` instead of preserving the bug. When a previous
attempt failed, use its failure output and the preserved test diff to change the
approach rather than repeating the same patch."""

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
        f"{baseline_section}"
        f"Previous failure output:\n{previous_failure[:8000]}\n\n"
        f"Relevant code:\n{code_evidence[:14000]}\n"
    )
