"""Pull-request agent: branch, commit, push, and audited PR creation."""

from __future__ import annotations

import time
from typing import Any

from app.agents.common import AgentServices, elapsed_ms
from app.orchestrator.state import IncidentState, TraceEvent
from app.tools.github_pr import GitHubPRClient, IncidentPRContext


class PullRequestAgent:
    def __init__(self, services: AgentServices) -> None:
        self._services = services

    async def __call__(self, state: IncidentState) -> dict[str, Any]:
        services = self._services
        started = time.monotonic()
        events: list[TraceEvent] = [
            await services.emit(
                state,
                node="open_pr",
                event_type="node_start",
                message="Opening pull request",
                attempt=int(state.get("attempt_count", 0)),
            )
        ]
        repo = state.get("repo_path", "")
        incident_id = str(state.get("incident_id", ""))
        if not repo or not incident_id:
            events.append(
                await services.emit(
                    state,
                    node="open_pr",
                    event_type="error",
                    message="Missing repository or incident id before PR creation",
                    attempt=int(state.get("attempt_count", 0)),
                    duration_ms=elapsed_ms(started),
                )
            )
            return _escalated(events, "Missing repository or incident id before PR creation")

        hypothesis = state.get("root_cause_hypothesis") or {}
        repro_path = state.get("repro_script_path")
        diff = state.get("suite_diff") or {}
        files_changed = sorted(
            {
                *(state.get("files_changed") or []),
                *([repro_path] if repro_path else []),
            }
        )
        pr_context = IncidentPRContext(
            incident_id=incident_id,
            fingerprint=str(state.get("fingerprint", "")),
            exception_type=str(state.get("exception_type", "Remediation")),
            error_summary=str(state.get("error_summary", "")),
            root_cause_hypothesis=str(hypothesis.get("root_cause", "")),
            repro_verified=bool(state.get("repro_verified", False)),
            repro_summary=(
                f"Regression test {state.get('repro_script_path')} failed before "
                "the patch and passes after it."
            ),
            patch_summary=str(state.get("patch_summary", "")),
            files_changed=files_changed,
            attempts=int(state.get("attempt_count", 0)),
            confidence_score=float(state.get("confidence_score", 0.0)),
            verification_summary=str(state.get("verification_summary", "")),
            tests_passed=bool(state.get("test_passed", False)),
            tests_verified=bool(state.get("verification_verified", False)),
            pre_existing_failures=int(diff.get("pre_existing_failure_count", 0) or 0),
            pre_existing_env_errors=int(diff.get("pre_existing_env_error_count", 0) or 0),
            new_regressions=int(diff.get("new_regression_count", 0) or 0),
            trace_id=state.get("trace_id"),
        )

        try:
            branch = await services.git.create_branch(repo, incident_id)
            await services.git.commit_all(
                repo,
                f"fix: remediate incident {incident_id[:8]}",
            )
            await services.git.push_branch(repo, branch, config=services.config)
            client = GitHubPRClient(services.settings, services.config)
            try:
                result = await client.create_incident_pr(
                    services.config.repo_url or state.get("repo_url"),
                    branch,
                    pr_context,
                )
            finally:
                await client.aclose()
        except Exception as exc:  # noqa: BLE001 - escalate instead of crashing graph
            events.append(
                await services.emit(
                    state,
                    node="open_pr",
                    event_type="error",
                    message=f"PR creation failed: {exc}",
                    duration_ms=elapsed_ms(started),
                )
            )
            return _escalated(events, f"PR creation failed: {exc}")

        events.append(
            await services.emit(
                state,
                node="open_pr",
                event_type="node_end",
                message=f"Pull request created: {result.url}",
                duration_ms=elapsed_ms(started),
                data={"pr_url": result.url, "branch": branch, "draft": result.draft},
            )
        )
        return {
            "pr_url": result.url,
            "branch_name": branch,
            "status": "awaiting_approval",
            "trace_events": events,
        }


def _escalated(events: list[TraceEvent], reason: str) -> dict[str, Any]:
    return {
        "status": "escalated",
        "failure_reason": reason,
        "trace_events": events,
    }
