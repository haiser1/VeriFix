from __future__ import annotations

import asyncio
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any, TypeVar, cast

import pytest
from langgraph.checkpoint.memory import InMemorySaver
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.agents.common import AgentServices
from app.agents.models import PatchPlan, ReproPlan, RootCauseHypothesis
from app.config import Settings
from app.models import Incident, RemediationRun
from app.orchestrator.checkpointer import incident_state_serde
from app.orchestrator.graph import (
    AgentNodes,
    build_graph,
    route_after_patch,
    route_after_reproduce,
    route_after_triage,
    route_after_verify,
)
from app.orchestrator.resume import hydrate_retry_repo
from app.orchestrator.service import RemediationService
from app.orchestrator.state import IncidentState, make_event
from app.sandbox.runner import SandboxResult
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


class _StatusRecordingSandbox(FakeSandbox):
    def __init__(
        self,
        responses: Sequence[SandboxResult],
        session_factory: async_sessionmaker[AsyncSession],
    ) -> None:
        super().__init__(responses)
        self._session_factory = session_factory
        self.statuses: list[tuple[str, str, str]] = []

    async def run(
        self,
        workspace: str,
        command: list[str],
        timeout_seconds: int | None = None,
        labels: dict[str, str] | None = None,
        include_node_modules: bool = False,
        artifact_paths: Sequence[str] = (),
    ) -> SandboxResult:
        async with self._session_factory() as session:
            incident = await session.get(Incident, "incident-svc")
            run = await session.scalar(
                select(RemediationRun).order_by(RemediationRun.created_at.desc())
            )
        assert incident is not None
        assert run is not None
        self.statuses.append(
            ((labels or {}).get("phase", ""), str(incident.status), str(run.status))
        )
        return await super().run(
            workspace,
            command,
            timeout_seconds,
            labels,
            include_node_modules,
            artifact_paths,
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
    assert route_after_patch({"patch_diff": "diff"}) == "verify"
    assert route_after_patch({"patch_diff": "diff", "status": "escalated"}) == "escalate"
    assert route_after_patch({"patch_diff": None, "attempt_count": 1, "max_attempts": 3}) == "patch"
    assert route_after_patch({"patch_diff": None, "attempt_count": 3, "max_attempts": 3}) == (
        "escalate"
    )
    assert route_after_verify({"test_passed": True}) == "open_pr"
    assert route_after_verify({"test_passed": False, "status": "escalated"}) == "escalate"
    assert route_after_verify({"test_passed": False, "status": "patching"}) == "patch"
    assert route_after_patch({"patch_diff": "diff"}) == "verify"
    assert route_after_patch({"patch_diff": None, "status": "escalated"}) == "escalate"
    assert route_after_patch({"patch_diff": None, "status": "patching"}) == "patch"


@pytest.mark.asyncio
async def test_graph_retries_rejected_patch_without_verifying() -> None:
    calls: list[str] = []

    async def patch(state: IncidentState) -> dict[str, Any]:
        calls.append("patch")
        attempt = int(state.get("attempt_count", 0)) + 1
        if attempt == 1:
            return {
                "attempt_count": attempt,
                "patch_diff": None,
                "status": "patching",
                "failure_reason": "Patch rejected by DiffGuard: syntax error",
                "trace_events": [_event("patch")],
            }
        return {
            "attempt_count": attempt,
            "patch_diff": f"diff-{attempt}",
            "status": "patching",
            "trace_events": [_event("patch")],
        }

    async def verify(state: IncidentState) -> dict[str, Any]:
        calls.append("verify")
        return {"test_passed": True, "status": "verifying", "confidence_score": 1.0}

    async def open_pr(state: IncidentState) -> dict[str, Any]:
        calls.append("open_pr")
        return {"status": "awaiting_approval", "pr_url": "https://example.test/pr/2"}

    async def unused(state: IncidentState) -> dict[str, Any]:
        calls.append("unused")
        return {}

    graph = build_graph(
        cast(AgentServices, None),
        checkpointer=InMemorySaver(serde=incident_state_serde()),
        nodes=AgentNodes(
            triage=unused,
            reproduce=unused,
            patch=patch,
            verify=verify,
            open_pr=open_pr,
            escalate=unused,
        ),
    )
    final = await graph.ainvoke(
        {
            "incident_id": "incident-1",
            "resume_from": "patch",
            "repro_verified": True,
            "max_attempts": 3,
        },
        config={"configurable": {"thread_id": "incident-rejected-patch"}},
    )

    # The rejected patch retries the patcher; verify only sees the accepted one.
    assert calls == ["patch", "patch", "verify", "open_pr"]
    assert final["attempt_count"] == 2
    assert final["pr_url"] == "https://example.test/pr/2"


@pytest.mark.asyncio
async def test_graph_escalates_when_patch_attempts_are_exhausted() -> None:
    calls: list[str] = []

    async def patch(state: IncidentState) -> dict[str, Any]:
        calls.append("patch")
        attempt = int(state.get("attempt_count", 0)) + 1
        max_attempts = int(state.get("max_attempts", 3))
        if attempt > max_attempts:
            return {
                "attempt_count": attempt - 1,
                "status": "escalated",
                "failure_reason": "Maximum patch attempts reached",
                "trace_events": [_event("patch")],
            }
        return {
            "attempt_count": attempt,
            "patch_diff": None,
            "status": "patching",
            "failure_reason": "Patch rejected by DiffGuard: syntax error",
            "trace_events": [_event("patch")],
        }

    async def verify(state: IncidentState) -> dict[str, Any]:
        calls.append("verify")
        return {}

    async def escalate(state: IncidentState) -> dict[str, Any]:
        calls.append("escalate")
        return {"status": "escalated"}

    async def unused(state: IncidentState) -> dict[str, Any]:
        calls.append("unused")
        return {}

    graph = build_graph(
        cast(AgentServices, None),
        checkpointer=InMemorySaver(serde=incident_state_serde()),
        nodes=AgentNodes(
            triage=unused,
            reproduce=unused,
            patch=patch,
            verify=verify,
            open_pr=unused,
            escalate=escalate,
        ),
    )
    final = await graph.ainvoke(
        {
            "incident_id": "incident-1",
            "resume_from": "patch",
            "repro_verified": True,
            "max_attempts": 2,
        },
        config={"configurable": {"thread_id": "incident-exhausted-patch"}},
    )

    assert calls == ["patch", "patch", "escalate"]
    assert "verify" not in calls
    assert final["status"] == "escalated"


@pytest.mark.asyncio
async def test_graph_retries_rejected_patch_then_verifies() -> None:
    calls: list[str] = []

    async def unused(state: IncidentState) -> dict[str, Any]:
        calls.append("unused")
        return {}

    async def patch(state: IncidentState) -> dict[str, Any]:
        attempt = int(state.get("attempt_count", 0)) + 1
        calls.append(f"patch-{attempt}")
        if attempt == 1:
            return {
                "attempt_count": attempt,
                "patch_diff": None,
                "status": "patching",
                "last_stderr": "rejected by DiffGuard",
            }
        return {
            "attempt_count": attempt,
            "patch_diff": "diff-2",
            "status": "patching",
            "last_stderr": "",
        }

    async def verify(state: IncidentState) -> dict[str, Any]:
        calls.append("verify")
        return {"test_passed": True, "status": "verifying", "confidence_score": 1.0}

    async def open_pr(state: IncidentState) -> dict[str, Any]:
        calls.append("open_pr")
        return {"status": "awaiting_approval", "pr_url": "https://example.test/pr/2"}

    graph = build_graph(
        cast(AgentServices, None),
        checkpointer=InMemorySaver(serde=incident_state_serde()),
        nodes=AgentNodes(
            triage=unused,
            reproduce=unused,
            patch=patch,
            verify=verify,
            open_pr=open_pr,
            escalate=unused,
        ),
    )
    final = await graph.ainvoke(
        {
            "incident_id": "incident-1",
            "resume_from": "patch",
            "max_attempts": 3,
            "trace_events": [],
        },
        config={"configurable": {"thread_id": "incident-patch-retry"}},
    )

    assert calls == ["patch-1", "patch-2", "verify", "open_pr"]
    assert final["attempt_count"] == 2
    assert final["status"] == "awaiting_approval"


@pytest.mark.asyncio
async def test_graph_stops_after_patch_attempts_without_verify() -> None:
    calls: list[str] = []

    async def unused(state: IncidentState) -> dict[str, Any]:
        calls.append("unused")
        return {}

    async def patch(state: IncidentState) -> dict[str, Any]:
        attempt = int(state.get("attempt_count", 0)) + 1
        calls.append(f"patch-{attempt}")
        return {
            "attempt_count": attempt,
            "patch_diff": None,
            "status": "patching",
            "last_stderr": "patch never validated",
        }

    async def verify(state: IncidentState) -> dict[str, Any]:
        calls.append("verify")
        return {"test_passed": True}

    async def escalate(state: IncidentState) -> dict[str, Any]:
        calls.append("escalate")
        return {
            "status": "escalated",
            "failure_reason": state.get("last_stderr") or "",
        }

    graph = build_graph(
        cast(AgentServices, None),
        checkpointer=InMemorySaver(serde=incident_state_serde()),
        nodes=AgentNodes(
            triage=unused,
            reproduce=unused,
            patch=patch,
            verify=verify,
            open_pr=unused,
            escalate=escalate,
        ),
    )
    final = await graph.ainvoke(
        {
            "incident_id": "incident-1",
            "resume_from": "patch",
            "max_attempts": 2,
            "trace_events": [],
        },
        config={"configurable": {"thread_id": "incident-patch-exhausted"}},
    )

    assert calls == ["patch-1", "patch-2", "escalate"]
    assert "verify" not in calls
    assert final["status"] == "escalated"
    assert final["failure_reason"] == "patch never validated"


def test_resume_rejects_patch_touching_repro_script(tmp_path: Path) -> None:
    repo = make_repo(tmp_path)
    repro_path = "tests/test_orders.py"
    repro_code = (repo / repro_path).read_text(encoding="utf-8")
    patch = diff_for(repo, {repro_path: repro_code + "\n# tampered\n"})

    stage = hydrate_retry_repo(
        str(repo),
        {
            "repro_script_path": repro_path,
            "repro_code": repro_code,
            "patch_diff": patch,
        },
        "verify",
        phase3_settings(tmp_path),
    )

    assert stage == "patch"
    assert (repo / repro_path).read_text(encoding="utf-8") == repro_code


@pytest.mark.asyncio
async def test_graph_resumes_from_requested_stage() -> None:
    calls: list[str] = []

    async def unused(state: IncidentState) -> dict[str, Any]:
        calls.append("unused")
        return {}

    async def patch(state: IncidentState) -> dict[str, Any]:
        calls.append("patch")
        return {"patch_diff": "diff", "attempt_count": 1}

    async def verify(state: IncidentState) -> dict[str, Any]:
        calls.append("verify")
        return {"test_passed": True, "status": "verifying", "confidence_score": 1.0}

    async def open_pr(state: IncidentState) -> dict[str, Any]:
        calls.append("open_pr")
        return {"status": "awaiting_approval", "pr_url": "https://example.test/pr/1"}

    graph = build_graph(
        cast(AgentServices, None),
        checkpointer=InMemorySaver(serde=incident_state_serde()),
        nodes=AgentNodes(
            triage=unused,
            reproduce=unused,
            patch=patch,
            verify=verify,
            open_pr=open_pr,
            escalate=unused,
        ),
    )
    final = await graph.ainvoke(
        {
            "incident_id": "incident-1",
            "resume_from": "patch",
            "root_cause_hypothesis": {"root_cause": "x"},
            "repro_verified": True,
            "max_attempts": 3,
        },
        config={"configurable": {"thread_id": "incident-resume"}},
    )

    assert calls == ["patch", "verify", "open_pr"]
    assert final["status"] == "awaiting_approval"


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
        '    code = promo.get("code", "")\n'
        '    return {"promo_code": code}\n'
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
    sandbox = _StatusRecordingSandbox(
        [
            sandbox_result(1, stdout="1 failed"),
            sandbox_result(
                1,
                stdout=("FAILED tests/test_orders.py::test_existing - AssertionError"),
            ),
            sandbox_result(
                1,
                stdout=(
                    "FAILED .verifix/repro/test_verifix_repro_incidentsvc.py::test_repro "
                    "- AssertionError"
                ),
            ),
            sandbox_result(0),
            sandbox_result(0, stdout="5 passed"),
        ],
        session_factory,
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
    assert len(sandbox.calls) == 5
    assert sandbox.statuses == [
        ("reproducer", "reproducing", "reproducing"),
        ("baseline", "patching", "patching"),
        ("verify-repro", "verifying", "verifying"),
        ("verify-repro", "verifying", "verifying"),
        ("verifier", "verifying", "verifying"),
    ]
    assert (repo / "app" / "orders.py").read_text(encoding="utf-8") == fixed_source
    assert (repo / ".verifix" / "repro" / "test_verifix_repro_incidentsvc.py").exists()
    assert _FakePRClient.contexts[0].exception_type == "TypeError"

    async with session_factory() as session:
        incident = await session.get(Incident, "incident-svc")
        assert incident is not None
        assert incident.status == "awaiting_approval"


_T = TypeVar("_T", bound=BaseModel)


class _BlockingLLM(FakeLLM):
    def __init__(
        self,
        responses: Sequence[BaseModel | Exception],
        started: asyncio.Event,
        release: asyncio.Event,
    ) -> None:
        super().__init__(responses)
        self.started = started
        self.release = release
        self.blocked = False

    async def complete_json(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        response_model: type[_T],
    ) -> _T:
        if not self.blocked:
            self.blocked = True
            self.started.set()
            await self.release.wait()
        return await super().complete_json(
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            response_model=response_model,
        )


@pytest.mark.asyncio
async def test_prepare_retry_full_creates_new_run(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    async with session_factory() as session:
        session.add(
            Incident(
                incident_id="incident-full",
                fingerprint="fingerprint-full",
                source="sentry",
                service_name="orders-api",
                environment="production",
                exception_type="TypeError",
                error_summary="NoneType is not subscriptable",
                stack_trace="Traceback...",
                top_frames=[],
                repo_url="acme/widgets",
                base_commit="HEAD",
                scrubbed_payload={},
                status="escalated",
                failure_reason="old failure",
            )
        )
        session.add(
            RemediationRun(
                run_id="run-full",
                incident_id="incident-full",
                thread_id="thread-full",
                status="failed",
                attempt_count=2,
                confidence_score=0.4,
                failure_reason="old failure",
                pr_url="https://github.com/acme/widgets/pull/1",
                branch_name="verifix/old",
            )
        )
        await session.commit()

    service = RemediationService(
        settings=Settings(
            default_repo_url="acme/widgets",
            verifix_encryption_key="",
        ),
        session_factory=session_factory,
        redis=None,
        checkpointer=InMemorySaver(serde=incident_state_serde()),
        sandbox_runner=cast(Any, FakeSandbox([])),
        llm_factory=lambda _settings, _config: cast(Any, FakeLLM([])),
    )

    run_id, outcome = await service.prepare_retry("incident-full", mode="full")

    assert outcome == "queued"
    assert run_id is not None
    assert run_id != "run-full"
    async with session_factory() as session:
        incident = await session.get(Incident, "incident-full")
        runs = list((await session.execute(select(RemediationRun))).scalars())
    assert incident is not None
    assert incident.status == "queued"
    assert incident.failure_reason == ""
    assert incident.last_run_id == run_id
    assert len(runs) == 2
    old_run = next(run for run in runs if run.run_id == "run-full")
    new_run = next(run for run in runs if run.run_id == run_id)
    assert old_run.status == "failed"
    assert old_run.attempt_count == 2
    assert old_run.failure_reason == "old failure"
    assert old_run.pr_url == "https://github.com/acme/widgets/pull/1"
    assert old_run.branch_name == "verifix/old"
    assert new_run.status == "queued"
    assert new_run.attempt_count == 0
    assert new_run.confidence_score == 0.0
    assert new_run.failure_reason == ""
    assert new_run.pr_url is None
    assert new_run.branch_name is None
    assert new_run.thread_id == run_id


@pytest.mark.asyncio
async def test_stop_pauses_run_and_resume_reuses_same_run(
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
        '    code = promo.get("code", "")\n'
        '    return {"promo_code": code}\n'
    )
    second_patch = diff_for(repo, {"app/orders.py": fixed_source})
    started = asyncio.Event()
    release = asyncio.Event()
    llm = _BlockingLLM(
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
        ],
        started=started,
        release=release,
    )
    sandbox = FakeSandbox(
        [
            sandbox_result(1, stdout="1 failed"),
            sandbox_result(
                1,
                stdout="FAILED tests/test_orders.py::test_existing - AssertionError",
            ),
            sandbox_result(
                1,
                stdout=(
                    "FAILED .verifix/repro/test_verifix_repro_incidentstop.py::test_repro "
                    "- AssertionError"
                ),
            ),
            sandbox_result(0),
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
                incident_id="incident-stop",
                fingerprint="fingerprint-stop",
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
                status="queued",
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

    task = asyncio.create_task(service.run("incident-stop"))
    await asyncio.wait_for(started.wait(), timeout=5)
    async with session_factory() as session:
        run = await session.scalar(select(RemediationRun))
    assert run is not None
    assert await service.request_stop("incident-stop", run.run_id) == (
        run.run_id,
        "stopping",
    )
    release.set()
    stopped = await task

    assert stopped.status == "paused"
    assert [call["response_model"] for call in llm.calls] == ["RootCauseHypothesis"]
    async with session_factory() as session:
        incident = await session.get(Incident, "incident-stop")
        runs = list((await session.execute(select(RemediationRun))).scalars())
    assert incident is not None
    assert incident.status == "paused"
    assert len(runs) == 1
    assert runs[0].run_id == run.run_id
    assert runs[0].status == "paused"

    resume_run_id, outcome = await service.prepare_resume("incident-stop")
    assert (resume_run_id, outcome) == (run.run_id, "queued")
    resumed = await service.run("incident-stop", run.run_id, resume=True)

    assert resumed.status == "awaiting_approval"
    assert resumed.run_id == run.run_id
    assert [call["response_model"] for call in llm.calls] == [
        "RootCauseHypothesis",
        "ReproPlan",
        "PatchPlan",
        "PatchPlan",
    ]
    assert len(sandbox.calls) == 5
    async with session_factory() as session:
        runs = list((await session.execute(select(RemediationRun))).scalars())
    assert len(runs) == 1
    assert runs[0].status == "awaiting_approval"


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


@pytest.mark.asyncio
async def test_retry_resumes_from_failed_stage_and_skips_earlier_agents(
    session_factory: async_sessionmaker[AsyncSession],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repo = make_repo(tmp_path)
    fixed_source = (
        "def create_order(promo):\n"
        "    promo = promo or {}\n"
        '    code = promo.get("code", "")\n'
        '    return {"promo_code": code}\n'
    )
    patch_diff = diff_for(repo, {"app/orders.py": fixed_source})
    llm = FakeLLM([PatchPlan(diff=patch_diff, summary="fixed", confidence=0.95)])
    sandbox = FakeSandbox([sandbox_result(0, stdout="5 passed")])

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

    checkpointer = InMemorySaver(serde=incident_state_serde())

    async def noop(state: IncidentState) -> dict[str, Any]:
        return {}

    seed_graph = build_graph(
        cast(AgentServices, None),
        checkpointer=checkpointer,
        nodes=AgentNodes(
            triage=noop,
            reproduce=noop,
            patch=noop,
            verify=noop,
            open_pr=noop,
            escalate=noop,
        ),
    )
    await seed_graph.aupdate_state(
        {"configurable": {"thread_id": "thread-prior"}},
        {
            "incident_id": "incident-retry",
            "run_id": "run-retry",
            "repo_path": str(repo),
            "root_cause_hypothesis": {
                "summary": "missing promo",
                "root_cause": "promo indexed without default",
                "suspected_files": ["app/orders.py"],
                "fix_strategy": "default promo",
                "confidence": 0.95,
            },
            "repro_verified": True,
            "repro_script_path": "tests/test_repro.py",
            "repro_code": "def test_repro():\n    assert True\n",
            "baseline_captured": True,
            "baseline_failed_tests": [],
            "baseline_output_hash": "",
            "attempt_count": 1,
            "max_attempts": 3,
            "trace_events": [],
        },
        as_node="reproduce",
    )

    async with session_factory() as session:
        session.add(
            Incident(
                incident_id="incident-retry",
                fingerprint="fingerprint-retry",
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
                status="escalated",
            )
        )
        session.add(
            RemediationRun(
                run_id="run-retry",
                incident_id="incident-retry",
                thread_id="thread-prior",
                status="escalated",
                created_at=datetime.now(UTC),
            )
        )
        await session.commit()

    service = RemediationService(
        settings=phase3_settings(
            tmp_path,
            default_repo_url="acme/widgets",
            github_pr_base_branch="main",
        ),
        session_factory=session_factory,
        redis=None,
        checkpointer=checkpointer,
        sandbox_runner=cast(Any, sandbox),
        llm_factory=lambda _settings, _config: cast(Any, llm),
    )

    result = await service.run("incident-retry", "run-retry", resume=True)

    assert result.status == "awaiting_approval"
    assert [call["response_model"] for call in llm.calls] == ["PatchPlan"]
    assert len(sandbox.calls) == 1
    assert len(_FakePRClient.contexts) == 1
    assert (repo / "tests" / "test_repro.py").exists()
    assert (repo / "app" / "orders.py").read_text(encoding="utf-8") == fixed_source
    async with session_factory() as session:
        runs = list((await session.execute(select(RemediationRun))).scalars())
    assert len(runs) == 1
    assert runs[0].run_id == "run-retry"
    assert runs[0].status == "awaiting_approval"
    assert runs[0].thread_id != "thread-prior"
