from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest
from langgraph.checkpoint.memory import InMemorySaver
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.agents.common import AgentServices
from app.agents.models import PatchPlan, ReproPlan, RootCauseHypothesis
from app.config import Settings
from app.models import Incident
from app.orchestrator.checkpointer import incident_state_serde
from app.orchestrator.graph import (
    AgentNodes,
    build_graph,
    route_after_reproduce,
    route_after_triage,
    route_after_verify,
)
from app.orchestrator.service import RemediationService
from app.orchestrator.state import IncidentState, make_event
from app.tools.git_ops import RepositoryInfo
from tests.helpers_phase3 import (
    FakeLLM,
    FakeSandbox,
    diff_for,
    git,
    make_repo,
    phase3_settings,
    sandbox_result,
)


def _event(node: str) -> Any:
    return make_event(
        incident_id="incident-1",
        node=node,
        event_type="node_end",
        message=f"{node} done",
    )


@pytest.mark.asyncio
async def test_graph_self_heals_failed_patch_then_opens_pr() -> None:
    calls: list[str] = []
    verify_attempts = 0

    async def triage(state: IncidentState) -> dict[str, Any]:
        calls.append("triage")
        return {
            "root_cause_hypothesis": {"root_cause": "missing promo"},
            "trace_events": [_event("triage")],
        }

    async def reproduce(state: IncidentState) -> dict[str, Any]:
        calls.append("reproduce")
        return {"repro_verified": True, "trace_events": [_event("reproduce")]}

    async def patch(state: IncidentState) -> dict[str, Any]:
        calls.append("patch")
        attempt = int(state.get("attempt_count", 0)) + 1
        return {
            "attempt_count": attempt,
            "patch_diff": f"diff-{attempt}",
            "trace_events": [_event("patch")],
        }

    async def verify(state: IncidentState) -> dict[str, Any]:
        nonlocal verify_attempts
        calls.append("verify")
        verify_attempts += 1
        passed = verify_attempts >= 2
        return {
            "test_passed": passed,
            "status": "verifying" if passed else "patching",
            "confidence_score": 1.0 if passed else 0.0,
            "trace_events": [_event("verify")],
        }

    async def open_pr(state: IncidentState) -> dict[str, Any]:
        calls.append("open_pr")
        return {
            "status": "awaiting_approval",
            "pr_url": "https://github.com/acme/widgets/pull/3",
            "trace_events": [_event("open_pr")],
        }

    async def escalate(state: IncidentState) -> dict[str, Any]:
        calls.append("escalate")
        return {"status": "escalated", "trace_events": [_event("escalate")]}

    graph = build_graph(
        cast(AgentServices, None),
        checkpointer=InMemorySaver(serde=incident_state_serde()),
        nodes=AgentNodes(
            triage=triage,
            reproduce=reproduce,
            patch=patch,
            verify=verify,
            open_pr=open_pr,
            escalate=escalate,
        ),
    )
    config = {"configurable": {"thread_id": "incident-1"}}

    final = await graph.ainvoke(
        {"incident_id": "incident-1", "max_attempts": 3, "trace_events": []},
        config=config,
    )

    assert calls == [
        "triage",
        "reproduce",
        "patch",
        "verify",
        "patch",
        "verify",
        "open_pr",
    ]
    assert final["attempt_count"] == 2
    assert final["test_passed"] is True
    assert final["status"] == "awaiting_approval"
    assert final["pr_url"] == "https://github.com/acme/widgets/pull/3"
    assert len(final["trace_events"]) == 7


@pytest.mark.asyncio
async def test_graph_escalates_when_reproduction_is_not_verified() -> None:
    calls: list[str] = []

    async def triage(state: IncidentState) -> dict[str, Any]:
        calls.append("triage")
        return {"root_cause_hypothesis": {"root_cause": "unknown"}}

    async def reproduce(state: IncidentState) -> dict[str, Any]:
        calls.append("reproduce")
        return {"repro_verified": False, "failure_reason": "cannot reproduce"}

    async def unused(state: IncidentState) -> dict[str, Any]:
        calls.append("unused")
        return {}

    async def escalate(state: IncidentState) -> dict[str, Any]:
        calls.append("escalate")
        return {"status": "escalated"}

    graph = build_graph(
        cast(AgentServices, None),
        checkpointer=InMemorySaver(serde=incident_state_serde()),
        nodes=AgentNodes(
            triage=triage,
            reproduce=reproduce,
            patch=unused,
            verify=unused,
            open_pr=unused,
            escalate=escalate,
        ),
    )
    final = await graph.ainvoke(
        {"incident_id": "incident-1", "trace_events": []},
        config={"configurable": {"thread_id": "incident-2"}},
    )

    assert calls == ["triage", "reproduce", "escalate"]
    assert final["status"] == "escalated"


def test_graph_routes() -> None:
    assert route_after_triage({"root_cause_hypothesis": {"root_cause": "x"}}) == "reproduce"
    assert route_after_triage({}) == "escalate"
    assert route_after_reproduce({"repro_verified": True}) == "patch"
    assert route_after_reproduce({}) == "escalate"
    assert route_after_verify({"test_passed": True}) == "open_pr"
    assert route_after_verify({"test_passed": False, "status": "escalated"}) == "escalate"
    assert route_after_verify({"test_passed": False, "status": "patching"}) == "patch"


class _FakePRClient:
    contexts: list[Any] = []

    def __init__(self, settings: Settings, config: Any) -> None:
        self._settings = settings
        self._config = config

    async def create_incident_pr(
        self,
        repo_url: str,
        branch: str,
        context: Any,
    ) -> Any:
        self.contexts.append(context)
        return SimpleNamespace(url="https://github.com/acme/widgets/pull/12", draft=False)

    async def aclose(self) -> None:
        return None


@pytest.mark.asyncio
async def test_remediation_service_runs_full_cycle_and_persists_status(
    session_factory: async_sessionmaker[AsyncSession],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repo = make_repo(tmp_path)
    original = (repo / "app" / "orders.py").read_text(encoding="utf-8")
    first_patch = diff_for(repo, {"app/orders.py": f"{original}\n# first attempt\n"})
    fixed_source = (
        "def create_order(promo):\n"
        "    promo = promo or {}\n"
        "    code = promo.get(\"code\", \"\")\n"
        "    return {\"promo_code\": code}\n"
    )
    second_patch = diff_for(repo, {"app/orders.py": fixed_source})
    llm = FakeLLM(
        [
            RootCauseHypothesis(
                summary="missing promo",
                root_cause="promo indexed without default",
                suspected_files=["app/orders.py"],
                fix_strategy="default promo",
                confidence=0.95,
            ),
            ReproPlan(
                test_path="tests/test_repro.py",
                test_code="def test_repro():\n    assert True\n",
                summary="repro",
            ),
            PatchPlan(diff=first_patch, summary="first", confidence=0.5),
            PatchPlan(diff=second_patch, summary="fixed", confidence=0.95),
        ]
    )
    sandbox = FakeSandbox(
        [
            sandbox_result(1, stdout="1 failed"),
            sandbox_result(
                1,
                stdout=(
                    "FAILED tests/test_orders.py::test_existing - AssertionError"
                ),
            ),
            sandbox_result(
                1,
                stdout=(
                    "FAILED tests/test_repro.py::test_repro - AssertionError"
                ),
            ),
            sandbox_result(0, stdout="5 passed"),
        ]
    )

    async def fake_clone(
        self: Any,
        repo_url: str | None,
        dest: str | Path,
        base_commit: str | None = None,
        config: Any = None,
    ) -> RepositoryInfo:
        return RepositoryInfo(
            path=str(repo),
            repo_url="acme/widgets",
            base_commit="HEAD",
            resolved_commit=git(repo, "rev-parse", "HEAD").strip(),
        )

    async def fake_push(
        self: Any,
        repo_dir: str | Path,
        branch: str,
        remote: str = "origin",
        config: Any = None,
    ) -> None:
        return None

    monkeypatch.setattr("app.orchestrator.service.GitOps.clone", fake_clone)
    monkeypatch.setattr("app.orchestrator.service.GitOps.push_branch", fake_push)
    monkeypatch.setattr("app.agents.pull_request.GitHubPRClient", _FakePRClient)
    _FakePRClient.contexts.clear()

    async with session_factory() as session:
        session.add(
            Incident(
                incident_id="incident-svc",
                fingerprint="fingerprint-svc",
                source="sentry",
                service_name="orders-api",
                environment="production",
                exception_type="TypeError",
                error_summary="NoneType is not subscriptable",
                stack_trace="Traceback...",
                top_frames=[{"filename": "app/orders.py", "lineno": 2}],
                repo_url="acme/widgets",
                base_commit="HEAD",
                scrubbed_payload={},
                status="triaging",
            )
        )
        await session.commit()

    settings = phase3_settings(
        tmp_path,
        default_repo_url="acme/widgets",
        github_pr_base_branch="main",
    )
    service = RemediationService(
        settings=settings,
        session_factory=session_factory,
        redis=None,
        checkpointer=InMemorySaver(serde=incident_state_serde()),
        sandbox_runner=cast(Any, sandbox),
        llm_factory=lambda _settings, _config: cast(Any, llm),
    )

    result = await service.run("incident-svc")

    assert result.status == "awaiting_approval"
    assert result.attempt_count == 2
    assert result.confidence_score == 0.95
    assert result.pr_url == "https://github.com/acme/widgets/pull/12"
    assert len(llm.calls) == 4
    assert len(sandbox.calls) == 4
    assert (repo / "app" / "orders.py").read_text(encoding="utf-8") == fixed_source
    assert (repo / "tests" / "test_repro.py").exists()
    assert _FakePRClient.contexts[0].exception_type == "TypeError"

    async with session_factory() as session:
        incident = await session.get(Incident, "incident-svc")
        assert incident is not None
        assert incident.status == "awaiting_approval"


@pytest.mark.asyncio
async def test_remediation_service_handles_missing_incident(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    settings = Settings(
        default_repo_url="acme/widgets",
        verifix_encryption_key="",
    )
    service = RemediationService(
        settings=settings,
        session_factory=session_factory,
        redis=None,
        checkpointer=InMemorySaver(serde=incident_state_serde()),
        sandbox_runner=cast(Any, FakeSandbox([])),
    )

    result = await service.run("missing")

    assert result.status == "not_found"

