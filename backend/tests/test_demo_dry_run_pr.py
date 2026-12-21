"""Dry-run pull-request policy for the demo workspace.

The load-bearing guarantee: with ``is_demo=True`` and
``DEMO_OPEN_REAL_PR=False`` the PR stage makes **zero** GitHub client calls and
persists a complete local preview instead.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import select

from app.agents.common import AgentServices
from app.agents.pull_request import PullRequestAgent
from app.core.config_resolver import ResolvedProjectConfig
from app.db import SessionFactory
from app.models import Incident, RemediationEvent, RemediationRun
from app.orchestrator.state import IncidentState


class _CountingGit:
    """Fails loudly if any Git write is attempted."""

    def __init__(self) -> None:
        self.calls: list[str] = []

    async def create_branch(self, repo: str, incident_id: str, config: Any = None) -> str:
        self.calls.append("create_branch")
        return "fix/verifix-demo"

    async def commit_all(self, repo: str, message: str) -> str:
        self.calls.append("commit_all")
        return "a" * 40

    async def push_branch(self, repo: str, branch: str, config: Any = None) -> None:
        self.calls.append("push_branch")


class _RecordingPublisher:
    def __init__(self) -> None:
        self.events: list[Any] = []

    async def emit(self, event: Any) -> None:
        self.events.append(event)


class _NullSandbox:
    async def run(self, *args: Any, **kwargs: Any) -> Any:
        raise AssertionError("the PR stage must not touch the sandbox")


class _NullLLM:
    async def aclose(self) -> None:
        return None


class _GitHubClientSpy:
    """Records every instantiation; the demo dry-run must never build one."""

    instances = 0
    drafts: list[bool] = []

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        _GitHubClientSpy.instances += 1

    async def create_incident_pr(self, *args: Any, **kwargs: Any) -> Any:
        _GitHubClientSpy.drafts.append(bool(kwargs.get("draft")))
        return SimpleNamespace(url="https://github.com/acme/widgets/pull/1", draft=False)

    async def aclose(self) -> None:
        return None


def _services(
    tmp_path: Path,
    *,
    is_demo: bool,
    demo_open_real_pr: bool,
    git: _CountingGit | None = None,
) -> tuple[AgentServices, _RecordingPublisher, _CountingGit]:
    settings = SimpleNamespace(
        demo_open_real_pr=demo_open_real_pr,
        pr_confidence_threshold=0.85,
        github_pr_base_branch="main",
        git_author_name="VeriFix Bot",
        git_author_email="bot@example.com",
        git_timeout_seconds=60,
        allowed_git_host_list=["github.com"],
        allow_local_repos=False,
    )
    config = ResolvedProjectConfig(
        repo_url="acme/widgets",
        default_branch="main",
        branch_prefix="fix/verifix-",
        confidence_threshold=0.85,
        is_demo=is_demo,
    )
    publisher = _RecordingPublisher()
    fake_git = git or _CountingGit()
    services = AgentServices(
        settings=settings,  # type: ignore[arg-type]
        config=config,
        llm=_NullLLM(),  # type: ignore[arg-type]
        publisher=publisher,
        git=fake_git,  # type: ignore[arg-type]
        sandbox=_NullSandbox(),
    )
    return services, publisher, fake_git


def _state() -> IncidentState:
    return {
        "incident_id": "incident-demo-1",
        "fingerprint": "fingerprint-1",
        "repo_path": "/tmp/repo",
        "repo_url": "acme/widgets",
        "exception_type": "TypeError",
        "error_summary": "NoneType",
        "root_cause_hypothesis": {"root_cause": "promo is optional"},
        "repro_script_path": "tests/test_repro.py",
        "repro_verified": True,
        "patch_summary": "default promo",
        "files_changed": ["app/orders.py"],
        "attempt_count": 1,
        "confidence_score": 0.91,
        "verification_summary": "tests pass",
        "test_passed": True,
        "verification_verified": True,
        "suite_diff": {"new_regression_count": 0},
    }


@pytest.mark.asyncio
async def test_demo_dry_run_makes_zero_github_calls(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("app.agents.pull_request.GitHubPRClient", _GitHubClientSpy)
    _GitHubClientSpy.instances = 0
    services, publisher, git = _services(tmp_path, is_demo=True, demo_open_real_pr=False)
    agent = PullRequestAgent(services)

    update = await agent(_state())

    assert _GitHubClientSpy.instances == 0
    assert git.calls == []
    assert update["status"] == "awaiting_approval"
    assert update["pr_mode"] == "simulated"
    assert update["pr_url"] is None
    assert update["branch_name"] == "fix/verifix-demo-incident"
    assert update["pr_title"] == "fix: TypeError in incident incident"
    assert "## VeriFix automated incident fix" in str(update["pr_body"])
    assert isinstance(update["is_draft"], bool)
    # The PR stage announced the simulated mode on the trace.
    end_event = publisher.events[-1]
    assert end_event.data["pr_mode"] == "simulated"
    assert "no branch or pull request was created" in end_event.message.lower()


@pytest.mark.asyncio
async def test_demo_dry_run_preview_matches_the_real_pr_body_builder(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("app.agents.pull_request.GitHubPRClient", _GitHubClientSpy)
    _GitHubClientSpy.instances = 0
    services, _, _ = _services(tmp_path, is_demo=True, demo_open_real_pr=False)

    update = await PullRequestAgent(services)(_state())

    from app.tools.github_pr import IncidentPRContext, build_pr_body, incident_draft_decision

    context = IncidentPRContext(
        incident_id="incident-demo-1",
        fingerprint="fingerprint-1",
        exception_type="TypeError",
        error_summary="NoneType",
        root_cause_hypothesis="promo is optional",
        repro_verified=True,
        repro_summary=(
            "Regression test tests/test_repro.py failed before the patch and passes after it."
        ),
        patch_summary="default promo",
        files_changed=["app/orders.py", "tests/test_repro.py"],
        attempts=1,
        confidence_score=0.91,
        verification_summary="tests pass",
        tests_passed=True,
        tests_verified=True,
        pre_existing_failures=0,
        pre_existing_env_errors=0,
        new_regressions=0,
        trace_id=None,
    )
    _, reasons = incident_draft_decision(context, services.settings)
    assert update["pr_body"] == build_pr_body(context, reasons)


@pytest.mark.asyncio
async def test_demo_with_real_pr_enabled_uses_github_with_incident_branch(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("app.agents.pull_request.GitHubPRClient", _GitHubClientSpy)
    _GitHubClientSpy.instances = 0
    _GitHubClientSpy.drafts = []
    services, _, git = _services(tmp_path, is_demo=True, demo_open_real_pr=True)

    update = await PullRequestAgent(services)(_state())

    assert _GitHubClientSpy.instances == 1
    # The demo target repo stays tidy: the real demo PR is opened as a draft.
    assert _GitHubClientSpy.drafts == [True]
    assert git.calls == ["create_branch", "commit_all", "push_branch"]
    assert update["pr_mode"] == "real"
    assert update["pr_url"] == "https://github.com/acme/widgets/pull/1"
    assert update["branch_name"] == "fix/verifix-demo"


@pytest.mark.asyncio
async def test_real_workspace_still_opens_a_github_pr(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("app.agents.pull_request.GitHubPRClient", _GitHubClientSpy)
    _GitHubClientSpy.instances = 0
    _GitHubClientSpy.drafts = []
    services, _, git = _services(tmp_path, is_demo=False, demo_open_real_pr=False)

    update = await PullRequestAgent(services)(_state())

    assert _GitHubClientSpy.instances == 1
    # A real workspace keeps the existing confidence-based draft policy.
    assert _GitHubClientSpy.drafts == [False]
    assert git.calls == ["create_branch", "commit_all", "push_branch"]
    assert update["pr_mode"] == "real"
    assert update["pr_url"] == "https://github.com/acme/widgets/pull/1"


@pytest.mark.asyncio
async def test_demo_approve_and_reject_never_call_github(
    client: httpx.AsyncClient,
    test_app: FastAPI,
    session_factory: SessionFactory,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A demo decision succeeds locally without a GitHub token or any API call.

    The run carries a ``pr_url`` on purpose: even then a demo workspace must not
    reach for the GitHub close-PR endpoint.
    """
    from app.api import hitl

    def _fail(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("the demo decision must not build a GitHub client")

    monkeypatch.setattr(hitl, "GitHubPRClient", _fail)
    headers, _ = await _demo_session(session_factory, test_app)

    approve = await client.post(
        "/api/v1/incidents/demo-hitl/approve",
        headers=headers,
        json={"reason": "looks good"},
    )
    assert approve.status_code == 200, approve.text
    body = approve.json()
    assert body["decision"] == "approved"
    assert body["status"] == "resolved"
    assert body["pr_mode"] == "simulated"
    assert body["pr_closed"] is False
    assert "simulated" in body["message"].lower()

    async with session_factory() as session:
        run = await session.get(RemediationRun, "demo-hitl-run")
        assert run is not None
        assert run.status == "resolved"
        event = await session.scalar(
            select(RemediationEvent).where(RemediationEvent.run_id == "demo-hitl-run")
        )
    assert event is not None
    assert event.data["pr_mode"] == "simulated"


@pytest.mark.asyncio
async def test_demo_reject_never_closes_a_pr_even_when_pr_url_is_set(
    client: httpx.AsyncClient,
    test_app: FastAPI,
    session_factory: SessionFactory,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.api import hitl

    def _fail(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("the demo decision must not build a GitHub client")

    monkeypatch.setattr(hitl, "GitHubPRClient", _fail)
    headers, _ = await _demo_session(session_factory, test_app)

    response = await client.post(
        "/api/v1/incidents/demo-reject/reject", headers=headers, json={"reason": "too broad"}
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["status"] == "escalated"
    assert body["pr_mode"] == "simulated"
    assert body["pr_closed"] is False
    assert "no github pull request exists" in body["message"].lower()


async def _demo_session(
    factory: SessionFactory,
    test_app: FastAPI,
) -> tuple[dict[str, str], str]:
    """A signed-in user inside a demo workspace, plus two awaiting-review runs."""
    from app.core.auth import create_session_token
    from app.models import User, Workspace, WorkspaceMember

    test_app.state.settings.jwt_secret_key = "demo-pr-tests"
    settings = test_app.state.settings
    async with factory() as session:
        user = User(github_user_id=771001, github_username="demo-hitl-user")
        session.add(user)
        await session.flush()
        workspace = Workspace(
            name="Demo Workspace", slug="demo-hitl", owner_id=user.id, is_demo=True
        )
        session.add(workspace)
        await session.flush()
        session.add(WorkspaceMember(workspace_id=workspace.id, user_id=user.id, role="owner"))
        for incident_id, run_id in (
            ("demo-hitl", "demo-hitl-run"),
            ("demo-reject", "demo-reject-run"),
        ):
            session.add(
                Incident(
                    incident_id=incident_id,
                    workspace_id=workspace.id,
                    fingerprint=f"{incident_id}-fingerprint",
                    source="sentry",
                    exception_type="TypeError",
                    error_summary="NoneType",
                    repo_url="haiser1/verifix-demo-target",
                    service_name="orders-api",
                    scrubbed_payload={},
                    status="awaiting_approval",
                    last_run_id=run_id,
                )
            )
            session.add(
                RemediationRun(
                    run_id=run_id,
                    workspace_id=workspace.id,
                    incident_id=incident_id,
                    thread_id=run_id,
                    status="awaiting_approval",
                    confidence_score=0.91,
                    # A real PR URL on a simulated run: the demo guard, not the
                    # NULL pr_url, is what keeps GitHub untouched.
                    pr_url="https://github.com/haiser1/verifix-demo-target/pull/9",
                    branch_name="fix/demo-promo000",
                    pr_mode="simulated",
                    pr_title="fix: TypeError",
                    pr_body="preview",
                )
            )
        await session.commit()
        workspace_id = workspace.id
    token = create_session_token(user.id, workspace_id, settings)
    return {"Authorization": f"Bearer {token}"}, str(workspace_id)
