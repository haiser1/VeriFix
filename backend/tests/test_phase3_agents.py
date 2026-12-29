from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import httpx
import pytest

from app.agents.common import AgentError, AgentServices
from app.agents.escalation import EscalationAgent
from app.agents.llm import LLMError, OpenAICompatibleLLM
from app.agents.models import (
    PatchPlan,
    RegressionTestPlan,
    ReproPlan,
    RootCauseHypothesis,
    SearchReplaceEdit,
)
from app.agents.patcher import PatcherAgent
from app.agents.pull_request import PullRequestAgent
from app.agents.reproducer import ReproducerAgent, _looks_like_test_failure
from app.agents.test_results import normalized_output_hash
from app.agents.triage import TriageAgent
from app.agents.verifier import VerifierAgent, _error_hash
from app.orchestrator.state import IncidentState
from app.tools.git_ops import GitOps
from tests.helpers_phase3 import (
    FakeLLM,
    FakeSandbox,
    RecordingPublisher,
    diff_for,
    fake_config,
    git,
    make_repo,
    phase3_settings,
    sandbox_result,
)


def _services(
    tmp_path: Path,
    llm: FakeLLM,
    sandbox: FakeSandbox,
    *,
    git_ops: Any | None = None,
    config: Any | None = None,
) -> AgentServices:
    settings = phase3_settings(tmp_path)
    return AgentServices(
        settings=settings,
        config=config if config is not None else fake_config(),
        llm=llm,
        publisher=RecordingPublisher(),
        git=git_ops if git_ops is not None else GitOps(settings),
        sandbox=sandbox,
    )


def _hypothesis() -> RootCauseHypothesis:
    return RootCauseHypothesis(
        summary="Missing promo crashes",
        root_cause="promo is optional but indexed directly",
        suspected_files=["app/orders.py", "app/missing.py", "../evil.py"],
        evidence=['promo["code"]'],
        fix_strategy="Default missing promo to an empty mapping",
        confidence=0.91,
    )


@pytest.mark.asyncio
async def test_triage_sanitizes_suspected_files_and_emits_events(
    tmp_path: Path,
) -> None:
    repo = make_repo(tmp_path)
    agent = TriageAgent(_services(tmp_path, FakeLLM([_hypothesis()]), FakeSandbox([])))
    state: IncidentState = {
        "incident_id": "incident-1",
        "repo_path": str(repo),
        "error_summary": "TypeError: NoneType",
        "stack_trace": "Traceback...",
        "top_frames": [{"filename": "app/orders.py", "lineno": 2, "function": "create_order"}],
        "trace_id": None,
    }

    update = await agent(state)

    hypothesis = cast(dict[str, Any], update["root_cause_hypothesis"])
    assert hypothesis["confidence"] == 0.91
    assert update["suspected_files"] == ["app/orders.py"]
    assert update["status"] == "triaging"
    assert [event.event_type for event in update["trace_events"]] == [
        "node_start",
        "tool_result",
        "tool_result",
        "tool_result",
        "tool_result",
        "node_end",
    ]
    assert update["trace_events"][2].data["file"] == "app/orders.py"
    assert update["trace_events"][3].data["symbol"] == "create_order"


@pytest.mark.asyncio
async def test_triage_requires_repository_and_reports_llm_failure(
    tmp_path: Path,
) -> None:
    agent = TriageAgent(_services(tmp_path, FakeLLM([]), FakeSandbox([])))
    with pytest.raises(AgentError, match="hydrated repository"):
        await agent({"incident_id": "incident-1"})

    repo = make_repo(tmp_path)
    failing = TriageAgent(
        _services(tmp_path, FakeLLM([RuntimeError("rate limited")]), FakeSandbox([]))
    )
    with pytest.raises(AgentError, match="LLM failed"):
        await failing(
            {
                "incident_id": "incident-1",
                "repo_path": str(repo),
                "top_frames": [],
            }
        )


@pytest.mark.asyncio
async def test_reproducer_writes_failing_test_and_verifies_it(
    tmp_path: Path,
) -> None:
    repo = make_repo(tmp_path)
    llm = FakeLLM(
        [
            ReproPlan(
                test_path="tests/test_repro.py",
                test_code=(
                    "from app.orders import create_order\n"
                    "\n"
                    "def test_missing_promo():\n"
                    "    assert create_order(None) == {'promo_code': ''}\n"
                ),
                summary="missing promo",
            )
        ]
    )
    sandbox = FakeSandbox([sandbox_result(1, stdout="1 failed", stderr="AssertionError")])
    agent = ReproducerAgent(_services(tmp_path, llm, sandbox))
    state: IncidentState = {
        "incident_id": "incident-1",
        "repo_path": str(repo),
        "error_summary": "TypeError",
        "root_cause_hypothesis": _hypothesis().model_dump(),
    }

    update = await agent(state)

    assert update["repro_verified"] is True
    assert update["status"] == "reproducing"
    assert update["repro_script_path"] == ".verifix/repro/test_verifix_repro_incident1.py"
    assert (
        (repo / ".verifix" / "repro" / "test_verifix_repro_incident1.py")
        .read_text(encoding="utf-8")
        .startswith("from app.orders")
    )
    assert sandbox.calls[0]["labels"]["phase"] == "reproducer"
    assert update["trace_events"][-1].event_type == "node_end"
    completion = update["trace_events"][-1]
    assert isinstance(completion.duration_ms, int)
    assert completion.duration_ms >= 0


@pytest.mark.asyncio
async def test_reproducer_avoids_overwriting_existing_test_path(tmp_path: Path) -> None:
    repo = make_repo(tmp_path)
    existing = repo / "tests" / "test_repro.py"
    existing.write_text("# existing regression test\n", encoding="utf-8")
    llm = FakeLLM(
        [
            ReproPlan(
                test_path="tests/test_repro.py",
                test_code=(
                    "from app.orders import create_order\n"
                    "\n"
                    "def test_missing_promo():\n"
                    "    create_order(None)\n"
                ),
                summary="missing promo",
            )
        ]
    )
    sandbox = FakeSandbox([sandbox_result(1, stdout="1 failed", stderr="TypeError")])
    agent = ReproducerAgent(_services(tmp_path, llm, sandbox))
    state: IncidentState = {
        "incident_id": "incident-1",
        "repo_path": str(repo),
        "error_summary": "TypeError",
        "root_cause_hypothesis": _hypothesis().model_dump(),
    }

    update = await agent(state)

    assert update["repro_verified"] is True
    assert update["repro_script_path"] == ".verifix/repro/test_verifix_repro_incident1.py"
    assert existing.read_text(encoding="utf-8") == "# existing regression test\n"
    assert (repo / ".verifix" / "repro" / "test_verifix_repro_incident1.py").exists()
    assert sandbox.calls[0]["command"][-1].endswith(
        ".verifix/repro/test_verifix_repro_incident1.py"
    )


@pytest.mark.asyncio
async def test_reproducer_reuses_the_incident_scoped_path_on_rerun(tmp_path: Path) -> None:
    repo = make_repo(tmp_path)
    plan = ReproPlan(
        test_path="tests/test_repro.py",
        test_code=(
            "from app.orders import create_order\n\n"
            "def test_repro():\n    create_order(None)\n"
        ),
        summary="missing promo",
    )
    llm = FakeLLM([plan, plan])
    sandbox = FakeSandbox(
        [
            sandbox_result(1, stdout="1 failed", stderr="TypeError"),
            sandbox_result(1, stdout="1 failed", stderr="TypeError"),
        ]
    )
    agent = ReproducerAgent(_services(tmp_path, llm, sandbox))
    state: IncidentState = {
        "incident_id": "incident-1",
        "repo_path": str(repo),
        "error_summary": "TypeError",
        "root_cause_hypothesis": _hypothesis().model_dump(),
    }

    first = await agent(state)
    second = await agent(cast(IncidentState, {**state, **first}))

    assert first["repro_script_path"] == ".verifix/repro/test_verifix_repro_incident1.py"
    # A rerun reuses the same path instead of leaving a ``_2`` file behind.
    assert second["repro_script_path"] == ".verifix/repro/test_verifix_repro_incident1.py"
    assert not (repo / ".verifix" / "repro" / "test_verifix_repro_incident1_2.py").exists()


@pytest.mark.asyncio
async def test_reproducer_repairs_invalid_reproduction_test(tmp_path: Path) -> None:
    repo = make_repo(tmp_path)
    first = ReproPlan(
        test_path="tests/test_repro.py",
        test_code="def test_repro():\n    assert True\n",
        summary="invalid request",
    )
    repaired = ReproPlan(
        test_path="tests/test_repro.py",
        test_code=(
            "import pytest\n"
            "from app.orders import create_order\n"
            "\n"
            "def test_repro():\n"
            "    create_order(None)\n"
        ),
        summary="corrected reproduction",
    )
    llm = FakeLLM([first, repaired])
    sandbox = FakeSandbox(
        [
            sandbox_result(
                1,
                stdout=(
                    "FAILED tests/test_repro.py::test_repro - "
                    "ValidationError: items.0.sku Field required"
                ),
            ),
            sandbox_result(
                1,
                stdout=(
                    "FAILED tests/test_repro.py::test_repro - "
                    "TypeError: 'NoneType' object is not subscriptable"
                ),
            ),
        ]
    )
    state: IncidentState = {
        "incident_id": "incident-1",
        "repo_path": str(repo),
        "exception_type": "TypeError",
        "root_cause_hypothesis": _hypothesis().model_dump(),
    }

    update = await ReproducerAgent(_services(tmp_path, llm, sandbox))(state)

    assert update["repro_verified"] is True
    assert len(llm.calls) == 2
    assert "Previous test code" in llm.calls[1]["user_prompt"]
    assert "ValidationError" in llm.calls[1]["user_prompt"]
    assert (
        (repo / ".verifix" / "repro" / "test_verifix_repro_incident1.py").read_text(
            encoding="utf-8"
        )
        == repaired.test_code
    )
    assert [call["labels"]["phase"] for call in sandbox.calls] == [
        "reproducer",
        "reproducer",
    ]
    assert update["trace_events"][-1].event_type == "node_end"


@pytest.mark.asyncio
async def test_reproducer_rejects_environment_and_wrong_exception_failures(
    tmp_path: Path,
) -> None:
    repo = make_repo(tmp_path)
    state: IncidentState = {
        "incident_id": "incident-1",
        "repo_path": str(repo),
        "exception_type": "TypeError",
        "root_cause_hypothesis": _hypothesis().model_dump(),
    }
    plan = ReproPlan(
        test_path="tests/test_repro.py",
        test_code="def test_repro():\n    assert False\n",
        summary="repro",
    )
    infra_sandbox = FakeSandbox(
        [
            sandbox_result(
                1,
                stdout="ModuleNotFoundError: No module named 'sentry_sdk'",
            )
        ]
    )
    infra = ReproducerAgent(_services(tmp_path, FakeLLM([plan]), infra_sandbox))
    update = await infra(state)
    assert update["repro_verified"] is False
    assert "environment" in str(update["failure_reason"])

    wrong_plan = ReproPlan(
        test_path="tests/test_repro_wrong.py",
        test_code="def test_repro_wrong():\n    assert False\n",
        summary="repro",
    )
    wrong_exception = ReproducerAgent(
        _services(
            tmp_path,
            FakeLLM([wrong_plan]),
            FakeSandbox(
                [
                    sandbox_result(
                        1,
                        stdout=("FAILED tests/test_repro.py::test_repro - KeyError: 'code'"),
                    )
                ]
            ),
        )
    )
    update = await wrong_exception(state)
    assert update["repro_verified"] is False
    assert "KeyError" in str(update["failure_reason"])
    assert "TypeError" in str(update["failure_reason"])


@pytest.mark.asyncio
async def test_reproducer_reports_sandbox_setup_failure_as_environment(
    tmp_path: Path,
) -> None:
    repo = make_repo(tmp_path)
    plan = ReproPlan(
        test_path="tests/test_repro.py",
        test_code="def test_repro():\n    assert False\n",
        summary="repro",
    )
    sandbox = FakeSandbox(
        [
            sandbox_result(
                1,
                stdout=(
                    "ERROR at setup of test_list_movies (app/__init__.py:30)\n"
                    "E   ValueError: invalid literal for int() with base 10: 'None'"
                ),
            )
        ]
    )
    agent = ReproducerAgent(
        _services(
            tmp_path,
            FakeLLM([plan]),
            sandbox,
        )
    )

    update = await agent(
        {
            "incident_id": "incident-setup-error",
            "repo_path": str(repo),
            "exception_type": "AttributeError",
            "root_cause_hypothesis": _hypothesis().model_dump(),
        }
    )

    reason = str(update["failure_reason"])
    assert update["repro_verified"] is False
    assert "sandbox environment" in reason
    assert "not the incident's" not in reason


@pytest.mark.asyncio
async def test_reproducer_blames_the_generated_test_not_the_sandbox(
    tmp_path: Path,
) -> None:
    """A test that never ran is a bad test, not a broken sandbox."""
    repo = make_repo(tmp_path)
    plan = ReproPlan(
        test_path="tests/test_repro.py",
        test_code="def test_repro():\n    assert False\n",
        summary="repro",
    )
    sandbox = FakeSandbox(
        [
            sandbox_result(
                1,
                stdout=(
                    "ERROR collecting .verifix/repro/test_repro.py\n"
                    "ModuleNotFoundError: No module named 'app.orders'"
                ),
            )
        ]
    )
    agent = ReproducerAgent(_services(tmp_path, FakeLLM([plan]), sandbox))

    update = await agent(
        {
            "incident_id": "incident-collection-error",
            "repo_path": str(repo),
            "exception_type": "TypeError",
            "root_cause_hypothesis": _hypothesis().model_dump(),
        }
    )

    reason = str(update["failure_reason"])
    assert update["repro_verified"] is False
    # The old wording pointed at the sandbox, which sent people to fix an
    # environment that was fine.
    assert "sandbox" not in reason
    assert "generated reproduction test did not run" in reason
    assert "imports" in reason


@pytest.mark.asyncio
async def test_reproducer_reports_no_tests_ran_as_a_generated_test_problem(
    tmp_path: Path,
) -> None:
    repo = make_repo(tmp_path)
    plan = ReproPlan(
        test_path="tests/test_repro.py",
        test_code="def test_repro():\n    assert False\n",
        summary="repro",
    )
    sandbox = FakeSandbox([sandbox_result(5, stdout="no tests ran in 0.01s")])
    agent = ReproducerAgent(_services(tmp_path, FakeLLM([plan]), sandbox))

    update = await agent(
        {
            "incident_id": "incident-no-tests",
            "repo_path": str(repo),
            "exception_type": "TypeError",
            "root_cause_hypothesis": _hypothesis().model_dump(),
        }
    )

    reason = str(update["failure_reason"])
    assert "sandbox" not in reason
    assert "generated reproduction test did not run" in reason


@pytest.mark.asyncio
async def test_reproducer_blames_the_sandbox_for_a_missing_dependency(
    tmp_path: Path,
) -> None:
    """A dependency the image never installed is an environment problem."""
    repo = make_repo(tmp_path)
    plan = ReproPlan(
        test_path="tests/test_repro.py",
        test_code="def test_repro():\n    assert False\n",
        summary="repro",
    )
    sandbox = FakeSandbox(
        [sandbox_result(1, stdout="ModuleNotFoundError: No module named 'sentry_sdk'")]
    )
    agent = ReproducerAgent(_services(tmp_path, FakeLLM([plan]), sandbox))

    update = await agent(
        {
            "incident_id": "incident-missing-dep",
            "repo_path": str(repo),
            "exception_type": "TypeError",
            "root_cause_hypothesis": _hypothesis().model_dump(),
        }
    )

    reason = str(update["failure_reason"])
    assert "sandbox environment" in reason
    assert "sentry_sdk" in reason


@pytest.mark.asyncio
async def test_reproducer_runs_test_with_declared_python_dependencies(
    tmp_path: Path,
) -> None:
    repo = make_repo(tmp_path)
    (repo / "pyproject.toml").write_text(
        '[project]\nname = "orders"\ndependencies = ["missing-dependency>=1"]\n',
        encoding="utf-8",
    )
    llm = FakeLLM(
        [
            ReproPlan(
                test_path="tests/test_repro.py",
                test_code="def test_repro():\n    assert False\n",
                summary="repro",
            )
        ]
    )
    sandbox = FakeSandbox(
        [sandbox_result(1, stdout="FAILED tests/test_repro.py::test_repro - TypeError")]
    )
    agent = ReproducerAgent(_services(tmp_path, llm, sandbox))

    update = await agent(
        {
            "incident_id": "incident-dependencies",
            "repo_path": str(repo),
            "exception_type": "TypeError",
            "root_cause_hypothesis": _hypothesis().model_dump(),
        }
    )

    assert update["repro_verified"] is True
    assert sandbox.calls[0]["labels"]["phase"] == "reproducer"
    assert sandbox.calls[0]["command"][:3] == ["python", "-m", "pytest"]
    assert len(llm.calls) == 1


@pytest.mark.asyncio
async def test_patcher_preserves_test_diff_and_sends_repro_context(
    tmp_path: Path,
) -> None:
    repo = make_repo(tmp_path)
    original = (repo / "app" / "orders.py").read_text(encoding="utf-8")
    app_patch = diff_for(
        repo,
        {"app/orders.py": f"{original}\nFIRST_ATTEMPT = True\n"},
    )
    original_test = (repo / "tests" / "test_orders.py").read_text(encoding="utf-8")
    test_patch = diff_for(
        repo,
        {
            "tests/test_orders.py": (
                f"{original_test}\n\ndef test_seeded_regression():\n    assert True\n"
            )
        },
    )
    final_patch = diff_for(
        repo,
        {"app/orders.py": f"{original}\nSECOND_ATTEMPT = True\n"},
    )
    llm = FakeLLM(
        [
            PatchPlan(
                diff=app_patch,
                test_diff=test_patch,
                summary="first",
                confidence=0.8,
            ),
            PatchPlan(
                diff=final_patch,
                summary="second",
                confidence=0.9,
            ),
            RegressionTestPlan(
                files={
                    "tests/test_orders.py": (
                        f"{original_test}\n\ndef test_seeded_regression():\n    assert True\n"
                    )
                },
                summary="repair retained test",
            ),
        ]
    )
    sandbox = FakeSandbox(
        [
            sandbox_result(
                1,
                stdout=("FAILED tests/test_old.py::test_existing - AssertionError"),
            )
        ]
    )
    agent = PatcherAgent(_services(tmp_path, llm, sandbox))
    state: IncidentState = {
        "incident_id": "incident-1",
        "repo_path": str(repo),
        "repro_script_path": "tests/test_repro.py",
        "repro_code": "def test_repro():\n    assert False\n",
        "repro_expected_failure": "TypeError: NoneType",
        "repro_stdout": "1 failed",
        "repro_stderr": "TypeError",
        "root_cause_hypothesis": _hypothesis().model_dump(),
        "attempt_count": 0,
        "max_attempts": 3,
    }

    first = await agent(state)
    assert first["baseline_captured"] is True
    assert "test_seeded_regression" in (repo / "tests" / "test_orders.py").read_text(
        encoding="utf-8"
    )
    patch_event = next(
        event
        for event in first["trace_events"]
        if event.node == "patcher" and event.event_type == "tool_result"
    )
    assert patch_event.data["patch_diff"] == first["patch_diff"]

    second_state = dict(state)
    second_state.update(first)
    second_state["attempt_count"] = 1
    second_state["last_stderr"] = "FAILED tests/test_orders.py::test_create_order - AssertionError"
    second = await agent(cast(IncidentState, second_state))
    assert "test_seeded_regression" in second["test_diff"]
    assert "test_seeded_regression" in (repo / "tests" / "test_orders.py").read_text(
        encoding="utf-8"
    )
    assert "Regression-test updates preserved" in str(llm.calls[1]["user_prompt"])
    assert "### tests/test_orders.py (failing test)" in str(llm.calls[1]["user_prompt"])
    assert len(sandbox.calls) == 1


@pytest.mark.asyncio
async def test_patcher_requests_targeted_test_diff_when_missing(
    tmp_path: Path,
) -> None:
    repo = make_repo(tmp_path)
    original = (repo / "app" / "orders.py").read_text(encoding="utf-8")
    app_patch = diff_for(
        repo, {"app/orders.py": original.replace("code = promo", "code = promo or {}")}
    )
    original_test = (repo / "tests" / "test_orders.py").read_text(encoding="utf-8")
    test_patch = diff_for(
        repo,
        {
            "tests/test_orders.py": (
                f"{original_test}\n\ndef test_updated_expectation():\n    assert True\n"
            )
        },
    )
    llm = FakeLLM(
        [
            PatchPlan(diff=app_patch, summary="app fix", confidence=0.9),
            RegressionTestPlan(test_diff=test_patch, summary="test fix"),
        ]
    )
    agent = PatcherAgent(_services(tmp_path, llm, FakeSandbox([])))
    state: IncidentState = {
        "incident_id": "incident-1",
        "repo_path": str(repo),
        "root_cause_hypothesis": _hypothesis().model_dump(),
        "attempt_count": 1,
        "max_attempts": 3,
        "baseline_captured": True,
        "last_stderr": "FAILED tests/test_orders.py::test_create_order - AssertionError",
    }

    update = await agent(state)

    assert llm.calls[1]["response_model"] == "RegressionTestPlan"
    assert "### tests/test_orders.py (failing test)" in str(llm.calls[1]["user_prompt"])
    assert update["test_diff"] == test_patch
    assert "test_updated_expectation" in (repo / "tests" / "test_orders.py").read_text(
        encoding="utf-8"
    )


@pytest.mark.asyncio
async def test_patcher_builds_test_diff_from_full_file_repair(tmp_path: Path) -> None:
    repo = make_repo(tmp_path)
    original = (repo / "app" / "orders.py").read_text(encoding="utf-8")
    app_patch = diff_for(
        repo, {"app/orders.py": original.replace("code = promo", "code = promo or {}")}
    )
    test_path = repo / "tests" / "test_orders.py"
    original_test = test_path.read_text(encoding="utf-8")
    updated_test = f"{original_test}\n\ndef test_updated_expectation():\n    assert True\n"
    llm = FakeLLM(
        [
            PatchPlan(diff=app_patch, summary="app fix", confidence=0.9),
            RegressionTestPlan(files={"tests/test_orders.py": updated_test}, summary="test fix"),
        ]
    )
    agent = PatcherAgent(_services(tmp_path, llm, FakeSandbox([])))
    state: IncidentState = {
        "incident_id": "incident-1",
        "repo_path": str(repo),
        "root_cause_hypothesis": _hypothesis().model_dump(),
        "attempt_count": 1,
        "max_attempts": 3,
        "baseline_captured": True,
        "last_stderr": "FAILED tests/test_orders.py::test_create_order - AssertionError",
    }

    update = await agent(state)

    assert "test_updated_expectation" in update["test_diff"]
    assert "test_updated_expectation" in test_path.read_text(encoding="utf-8")


@pytest.mark.asyncio
async def test_patcher_keeps_rejected_test_diff_for_next_attempt(
    tmp_path: Path,
) -> None:
    repo = make_repo(tmp_path)
    original = (repo / "app" / "orders.py").read_text(encoding="utf-8")
    app_patch = diff_for(
        repo, {"app/orders.py": original.replace("code = promo", "code = promo or {}")}
    )
    bad_test_patch = (
        "--- a/tests/test_orders.py\n"
        "+++ b/tests/test_orders.py\n"
        "@@ -100,3 +100,3 @@\n"
        "-def test_old():\n"
        "+def test_new():\n"
        "     assert True\n"
    )
    llm = FakeLLM(
        [
            PatchPlan(
                diff=app_patch,
                test_diff=bad_test_patch,
                summary="first",
                confidence=0.8,
            ),
            PatchPlan(diff=app_patch, summary="second", confidence=0.9),
        ]
    )
    sandbox = FakeSandbox([sandbox_result(0, stdout="1 passed")])
    agent = PatcherAgent(_services(tmp_path, llm, sandbox))
    state: IncidentState = {
        "incident_id": "incident-1",
        "repo_path": str(repo),
        "root_cause_hypothesis": _hypothesis().model_dump(),
        "attempt_count": 0,
        "max_attempts": 3,
    }

    first = await agent(state)
    assert "git apply" in first["last_stderr"]
    assert first["rejected_test_diff"] == bad_test_patch

    second = await agent(cast(IncidentState, {**state, **first, "attempt_count": 1}))
    assert "Previous test_diff was rejected" in str(llm.calls[1]["user_prompt"])
    assert "test_old" in str(llm.calls[1]["user_prompt"])
    assert second["rejected_test_diff"] == ""


@pytest.mark.asyncio
async def test_patcher_preserves_valid_test_diff_when_app_diff_is_invalid(
    tmp_path: Path,
) -> None:
    repo = make_repo(tmp_path)
    bad_app_patch = (
        "--- a/app/orders.py\n+++ b/app/orders.py\n@@ -100,1 +100,1 @@\n-missing\n+still missing\n"
    )
    original_test = (repo / "tests" / "test_orders.py").read_text(encoding="utf-8")
    test_patch = diff_for(
        repo,
        {
            "tests/test_orders.py": (
                f"{original_test}\n\ndef test_updated_expectation():\n    assert True\n"
            )
        },
    )
    llm = FakeLLM(
        [PatchPlan(diff=bad_app_patch, test_diff=test_patch, summary="x", confidence=0.8)]
    )
    agent = PatcherAgent(_services(tmp_path, llm, FakeSandbox([])))
    state: IncidentState = {
        "incident_id": "incident-1",
        "repo_path": str(repo),
        "root_cause_hypothesis": _hypothesis().model_dump(),
        "attempt_count": 0,
        "max_attempts": 3,
        "baseline_captured": True,
    }

    update = await agent(state)

    assert "git apply" in update["last_stderr"]
    assert update["test_diff"] == test_patch
    assert update["rejected_test_diff"] == ""


@pytest.mark.asyncio
async def test_patcher_ignores_test_diff_for_untracked_repro(tmp_path: Path) -> None:
    repo = make_repo(tmp_path)
    original = (repo / "app" / "orders.py").read_text(encoding="utf-8")
    app_patch = diff_for(
        repo,
        {
            "app/orders.py": original.replace(
                'code = promo["code"]', 'code = promo["code"] if promo else ""'
            )
        },
    )
    repro_path = "tests/test_repro.py"
    (repo / repro_path).write_text(
        "from app.orders import create_order\n\ndef test_repro():\n    create_order(None)\n",
        encoding="utf-8",
    )
    repro_test_diff = (
        f"diff --git a/{repro_path} b/{repro_path}\n"
        "new file mode 100644\n"
        "--- /dev/null\n"
        f"+++ b/{repro_path}\n"
        "@@ -0,0 +1,2 @@\n"
        "+def test_repro():\n"
        "+    assert False\n"
    )
    llm = FakeLLM(
        [
            PatchPlan(
                diff=app_patch,
                test_diff=repro_test_diff,
                summary="guard promo",
                confidence=0.9,
            )
        ]
    )
    agent = PatcherAgent(_services(tmp_path, llm, FakeSandbox([])))
    state: IncidentState = {
        "incident_id": "incident-1",
        "repo_path": str(repo),
        "repro_script_path": repro_path,
        "repro_code": (repo / repro_path).read_text(encoding="utf-8"),
        "root_cause_hypothesis": _hypothesis().model_dump(),
        "attempt_count": 0,
        "max_attempts": 3,
        "baseline_captured": True,
    }

    update = await agent(state)

    assert update["test_diff"] is None
    assert 'code = promo["code"] if promo else ""' in (repo / "app/orders.py").read_text(
        encoding="utf-8"
    )
    assert not any(event.event_type == "error" for event in update["trace_events"])


@pytest.mark.asyncio
async def test_patcher_rejects_protected_repro_path_until_escalation(tmp_path: Path) -> None:
    repo = make_repo(tmp_path)
    repro_path = "tests/test_repro.py"
    repro = repo / repro_path
    repro.write_text("def test_repro():\n    assert True\n", encoding="utf-8")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "add repro")
    repro_patch = diff_for(repo, {repro_path: "def test_repro():\n    assert False\n"})
    llm = FakeLLM(
        [
            PatchPlan(diff=repro_patch, summary="edit repro", confidence=0.9),
            PatchPlan(diff=repro_patch, summary="edit repro again", confidence=0.9),
        ]
    )
    agent = PatcherAgent(_services(tmp_path, llm, FakeSandbox([])))
    state: IncidentState = {
        "incident_id": "incident-1",
        "repo_path": str(repo),
        "repro_script_path": repro_path,
        "repro_code": repro.read_text(encoding="utf-8"),
        "root_cause_hypothesis": _hypothesis().model_dump(),
        "attempt_count": 0,
        "max_attempts": 2,
        "baseline_captured": True,
    }

    first = await agent(state)

    assert first["status"] == "patching"
    assert first["patch_diff"] is None
    assert "Protected path cannot be modified: tests/test_repro.py" in str(first["last_stderr"])
    error = next(event for event in first["trace_events"] if event.event_type == "error")
    assert error.data["reason"] == "protected_path"
    assert error.data["failed_files"] == [repro_path]
    assert repro.read_text(encoding="utf-8") == "def test_repro():\n    assert True\n"

    second = await agent(cast(IncidentState, {**state, **first, "attempt_count": 1}))

    assert second["status"] == "escalated"
    assert "Maximum patch attempts reached" in str(second["failure_reason"])
    assert "Protected path cannot be modified" in str(second["failure_reason"])
    assert repro.read_text(encoding="utf-8") == "def test_repro():\n    assert True\n"


@pytest.mark.asyncio
async def test_patcher_records_reanchored_trace_metadata(tmp_path: Path) -> None:
    repo = make_repo(tmp_path)
    orders = repo / "app" / "orders.py"
    orders.write_text(
        "def create_order(promo):\n"
        "    if not promo:\n"
        '        return {"promo_code": ""}\n'
        '    code = promo["code"]\n'
        '    return {"promo_code": code}\n',
        encoding="utf-8",
    )
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "expand orders fixture")
    stale_patch = (
        "--- a/app/orders.py\n"
        "+++ b/app/orders.py\n"
        "@@ -1,6 +1,6 @@\n"
        " wrong_anchor = 0\n"
        " def create_order(promo):\n"
        "     if not promo:\n"
        '         return {"promo_code": ""}\n'
        '-    code = promo["code"]\n'
        '+    code = promo.get("code", "")\n'
        '     return {"promo_code": code}\n'
    )
    llm = FakeLLM([PatchPlan(diff=stale_patch, summary="safe promo", confidence=0.9)])
    agent = PatcherAgent(_services(tmp_path, llm, FakeSandbox([])))
    state: IncidentState = {
        "incident_id": "incident-1",
        "repo_path": str(repo),
        "root_cause_hypothesis": _hypothesis().model_dump(),
        "attempt_count": 0,
        "max_attempts": 3,
        "baseline_captured": True,
    }

    update = await agent(state)

    assert update["status"] == "patching"
    assert "promo.get" in (repo / "app" / "orders.py").read_text(encoding="utf-8")
    result_event = next(
        event for event in update["trace_events"] if event.event_type == "tool_result"
    )
    data = result_event.data
    assert data["reanchored"] is True
    assert data["canonical_diff"] == update["patch_diff"]
    assert data["reanchor_metadata"][0]["scope"] == "app"
    assert data["reanchor_metadata"][0]["matched_range"] == [4, 4]
    assert data["reanchor_metadata"][0]["line_delta"] == -1


@pytest.mark.asyncio
async def test_reproducer_uses_go_runtime_profile(tmp_path: Path) -> None:
    repo = make_repo(tmp_path)
    (repo / "go.mod").write_text("module example.com/orders\n\ngo 1.22\n", encoding="utf-8")
    llm = FakeLLM(
        [
            ReproPlan(
                test_path="repro_test.go",
                test_code=(
                    'package orders\n\nimport "testing"\n\nfunc TestMissingPromo(t *testing.T) {}\n'
                ),
                summary="missing promo",
            )
        ]
    )
    sandbox = FakeSandbox([sandbox_result(1, stdout="FAIL example.com/orders")])
    agent = ReproducerAgent(_services(tmp_path, llm, sandbox))
    state: IncidentState = {
        "incident_id": "incident-go",
        "repo_path": str(repo),
        "root_cause_hypothesis": _hypothesis().model_dump(),
    }

    update = await agent(state)

    assert update["repro_verified"] is True
    assert update["repro_script_path"] == "repro_test.go"
    assert (repo / "repro_test.go").exists()
    assert sandbox.calls[0]["command"] == ["go", "test", "./..."]
    prompt = str(llm.calls[0]["user_prompt"])
    assert "Language: Go (go)" in prompt
    assert "Recommended reproduction test path: repro_test.go" in prompt


@pytest.mark.asyncio
async def test_reproducer_rejects_unsafe_path_and_non_failing_test(
    tmp_path: Path,
) -> None:
    repo = make_repo(tmp_path)
    unsafe = FakeLLM([ReproPlan(test_path="../evil.py", test_code="x = 1\n", summary="unsafe")])
    sandbox = FakeSandbox([])
    agent = ReproducerAgent(_services(tmp_path, unsafe, sandbox))
    state: IncidentState = {
        "incident_id": "incident-1",
        "repo_path": str(repo),
        "root_cause_hypothesis": _hypothesis().model_dump(),
    }

    update = await agent(state)
    assert update["status"] == "escalated"
    assert update["repro_verified"] is False
    assert sandbox.calls == []

    passing = FakeLLM(
        [
            ReproPlan(
                test_path="tests/test_repro.py",
                test_code="def test_ok():\n    assert True\n",
                summary="not failing",
            )
        ]
    )
    sandbox = FakeSandbox([sandbox_result(0, stdout="1 passed")])
    agent = ReproducerAgent(_services(tmp_path, passing, sandbox))
    update = await agent(state)
    assert update["status"] == "escalated"
    assert update["repro_verified"] is False
    assert "did not fail" in str(update["failure_reason"])
    assert _looks_like_test_failure("1 failed") is True
    assert _looks_like_test_failure("all good") is False


@pytest.mark.asyncio
async def test_patcher_applies_valid_patch_and_resets_previous_attempts(
    tmp_path: Path,
) -> None:
    repo = make_repo(tmp_path)
    (repo / "tests" / "keep_me.py").write_text("KEEP = True\n", encoding="utf-8")
    (repo / "app" / "orders.py").write_text("# dirty\n", encoding="utf-8")
    patch = diff_for(
        repo,
        {
            "app/orders.py": (
                "def create_order(promo):\n"
                "    promo = promo or {}\n"
                '    code = promo.get("code", "")\n'
                '    return {"promo_code": code}\n'
            )
        },
    )
    llm = FakeLLM([PatchPlan(diff=patch, summary="default promo", confidence=0.93)])
    sandbox = FakeSandbox([sandbox_result(0, stdout="1 passed")])
    agent = PatcherAgent(_services(tmp_path, llm, sandbox))
    state: IncidentState = {
        "incident_id": "incident-1",
        "repo_path": str(repo),
        "repro_script_path": "tests/keep_me.py",
        "root_cause_hypothesis": _hypothesis().model_dump(),
        "attempt_count": 0,
        "max_attempts": 3,
    }

    update = await agent(state)

    assert update["attempt_count"] == 1
    assert update["files_changed"] == ["app/orders.py"]
    assert update["confidence_score"] == 0.93
    assert "promo = promo or {}" in (repo / "app" / "orders.py").read_text(encoding="utf-8")
    assert (repo / "tests" / "keep_me.py").exists()
    assert update["trace_events"][0].event_type == "node_start"
    assert sandbox.calls[0]["labels"]["phase"] == "baseline"


@pytest.mark.asyncio
async def test_patcher_rejects_invalid_patch_and_stops_at_max_attempts(
    tmp_path: Path,
) -> None:
    repo = make_repo(tmp_path)
    invalid = FakeLLM([PatchPlan(diff="not a patch", summary="bad", confidence=0.2)])
    sandbox = FakeSandbox([sandbox_result(0, stdout="1 passed")])
    agent = PatcherAgent(_services(tmp_path, invalid, sandbox))
    state: IncidentState = {
        "incident_id": "incident-1",
        "repo_path": str(repo),
        "root_cause_hypothesis": _hypothesis().model_dump(),
        "attempt_count": 0,
        "max_attempts": 3,
    }

    update = await agent(state)
    assert update["attempt_count"] == 1
    assert update["patch_diff"] is None
    assert update["test_passed"] is False
    assert "git apply" in str(update["last_stderr"])

    stopped = PatcherAgent(_services(tmp_path, FakeLLM([]), FakeSandbox([])))
    update = await stopped({**state, "attempt_count": 3})
    assert update["status"] == "escalated"
    assert "Maximum patch attempts" in str(update["failure_reason"])


@pytest.mark.asyncio
async def test_git_reset_discards_tracked_and_preserves_untracked_keep_paths(
    tmp_path: Path,
) -> None:
    repo = make_repo(tmp_path)
    original = (repo / "app" / "orders.py").read_text(encoding="utf-8")
    (repo / "app" / "orders.py").write_text("# dirty\n", encoding="utf-8")
    (repo / "tests" / "keep.py").write_text("KEEP = 1\n", encoding="utf-8")
    (repo / "tests" / "drop.py").write_text("DROP = 1\n", encoding="utf-8")
    ops = GitOps(phase3_settings(tmp_path))

    await ops.reset_tracked(repo, keep_paths=["tests/keep.py"])

    assert (repo / "app" / "orders.py").read_text(encoding="utf-8") == original
    assert (repo / "tests" / "keep.py").exists()
    assert not (repo / "tests" / "drop.py").exists()


@pytest.mark.asyncio
async def test_verifier_passes_and_scores_confidence(tmp_path: Path) -> None:
    repo = make_repo(tmp_path)
    sandbox = FakeSandbox([sandbox_result(0, stdout="3 passed")])
    agent = VerifierAgent(_services(tmp_path, FakeLLM([]), sandbox))
    state: IncidentState = {
        "incident_id": "incident-1",
        "repo_path": str(repo),
        "patch_diff": "diff --git a/x b/x",
        "attempt_count": 1,
        "repro_verified": True,
        "files_changed": ["app/orders.py"],
    }

    update = await agent(state)

    assert update["test_passed"] is True
    assert update["confidence_score"] == 1.0
    assert update["status"] == "verifying"
    assert sandbox.calls[0]["labels"]["phase"] == "verifier"


@pytest.mark.asyncio
async def test_verifier_uses_profile_default_test_command(tmp_path: Path) -> None:
    repo = make_repo(tmp_path)
    config = fake_config(sandbox={"default_test_command": "python -m pytest -q"})
    sandbox = FakeSandbox([sandbox_result(0, stdout="3 passed")])
    agent = VerifierAgent(_services(tmp_path, FakeLLM([]), sandbox, config=config))
    state: IncidentState = {
        "incident_id": "incident-1",
        "repo_path": str(repo),
        "patch_diff": "diff --git a/x b/x",
        "attempt_count": 1,
        "repro_verified": True,
        "files_changed": ["app/orders.py"],
    }

    update = await agent(state)

    assert update["test_passed"] is True
    command = sandbox.calls[0]["command"]
    assert command[:4] == ["python", "-m", "pytest", "-q"]
    assert any(part.startswith("--junit-xml=") for part in command)


@pytest.mark.asyncio
async def test_verifier_accepts_unchanged_baseline_failures(tmp_path: Path) -> None:
    repo = make_repo(tmp_path)
    output = "FAILED tests/test_old.py::test_existing - AssertionError"
    sandbox = FakeSandbox([sandbox_result(1, stdout=output)])
    agent = VerifierAgent(_services(tmp_path, FakeLLM([]), sandbox))
    state: IncidentState = {
        "incident_id": "incident-1",
        "repo_path": str(repo),
        "patch_diff": "diff --git a/x b/x",
        "attempt_count": 1,
        "repro_verified": True,
        "repro_script_path": "tests/test_repro.py",
        "baseline_captured": True,
        "baseline_failed_tests": [
            "tests/test_old.py::test_existing",
            "tests/test_repro.py::test_repro",
        ],
        "baseline_output_hash": normalized_output_hash(output),
    }

    update = await agent(state)

    assert update["test_passed"] is True
    assert "no new test failures" in str(update["verification_summary"])
    assert update["confidence_components"]["repro_verified"] == 0.2


@pytest.mark.asyncio
async def test_verifier_retries_then_detects_stagnation(tmp_path: Path) -> None:
    repo = make_repo(tmp_path)
    failure = sandbox_result(1, stdout="1 failed", stderr="AssertionError: boom")
    sandbox = FakeSandbox([failure, failure])
    agent = VerifierAgent(_services(tmp_path, FakeLLM([]), sandbox))
    state: IncidentState = {
        "incident_id": "incident-1",
        "repo_path": str(repo),
        "patch_diff": "diff --git a/x b/x",
        "attempt_count": 1,
        "max_attempts": 3,
    }

    first = await agent(state)
    assert first["status"] == "patching"
    assert first["test_passed"] is False
    assert first["last_error_hash"]

    second = await agent(
        {
            **state,
            "last_error_hash": str(first["last_error_hash"]),
            "attempt_count": 2,
        }
    )
    assert second["status"] == "escalated"
    assert "Identical failure" in str(second["failure_reason"])


@pytest.mark.asyncio
async def test_verifier_skips_sandbox_without_patch_and_normalizes_hash(
    tmp_path: Path,
) -> None:
    repo = make_repo(tmp_path)
    sandbox = FakeSandbox([])
    agent = VerifierAgent(_services(tmp_path, FakeLLM([]), sandbox))
    update = await agent(
        {
            "incident_id": "incident-1",
            "repo_path": str(repo),
            "attempt_count": 0,
            "max_attempts": 3,
        }
    )
    assert update["status"] == "patching"
    assert sandbox.calls == []

    left = _error_hash("\x1b[31m/tmp/a.py:1 failed in 1.2s\x1b[0m")
    right = _error_hash("/tmp/other.py:1 failed in 9.9s")
    assert left == right


class _FakeGit:
    def __init__(self, *, fail_push: bool = False) -> None:
        self.fail_push = fail_push
        self.calls: list[str] = []

    async def create_branch(self, repo: str, incident_id: str) -> str:
        self.calls.append("create_branch")
        return "fix/sre-copilot-incident"

    async def commit_all(self, repo: str, message: str) -> str:
        self.calls.append("commit_all")
        return "a" * 40

    async def push_branch(self, repo: str, branch: str, config: Any = None) -> None:
        self.calls.append("push_branch")
        if self.fail_push:
            raise RuntimeError("push rejected")


class _FakePRClient:
    contexts: list[Any] = []

    def __init__(self, settings: Any, config: Any) -> None:
        self._settings = settings
        self._config = config

    async def create_incident_pr(
        self,
        repo_url: str,
        branch: str,
        context: Any,
    ) -> Any:
        self.contexts.append(context)
        return SimpleNamespace(
            url="https://github.com/acme/widgets/pull/11",
            draft=False,
        )

    async def aclose(self) -> None:
        return None


@pytest.mark.asyncio
async def test_pull_request_agent_commits_pushes_and_opens_pr(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("app.agents.pull_request.GitHubPRClient", _FakePRClient)
    _FakePRClient.contexts.clear()
    fake_git = _FakeGit()
    agent = PullRequestAgent(_services(tmp_path, FakeLLM([]), FakeSandbox([]), git_ops=fake_git))
    state: IncidentState = {
        "incident_id": "incident-1",
        "fingerprint": "fingerprint-1",
        "repo_path": "/tmp/repo",
        "repo_url": "acme/widgets",
        "exception_type": "TypeError",
        "error_summary": "NoneType",
        "root_cause_hypothesis": _hypothesis().model_dump(),
        "repro_script_path": "tests/test_repro.py",
        "repro_verified": True,
        "patch_summary": "default promo",
        "files_changed": ["app/orders.py"],
        "attempt_count": 2,
        "confidence_score": 0.91,
        "verification_summary": "tests pass",
        "test_passed": True,
    }

    update = await agent(state)

    assert update["status"] == "awaiting_approval"
    assert update["pr_url"] == "https://github.com/acme/widgets/pull/11"
    assert update["branch_name"] == "fix/sre-copilot-incident"
    assert fake_git.calls == ["create_branch", "commit_all", "push_branch"]
    assert _FakePRClient.contexts[0].exception_type == "TypeError"
    assert _FakePRClient.contexts[0].attempts == 2


@pytest.mark.asyncio
async def test_pull_request_failure_escalates(tmp_path: Path) -> None:
    fake_git = _FakeGit(fail_push=True)
    agent = PullRequestAgent(_services(tmp_path, FakeLLM([]), FakeSandbox([]), git_ops=fake_git))
    update = await agent(
        {
            "incident_id": "incident-1",
            "repo_path": "/tmp/repo",
            "root_cause_hypothesis": _hypothesis().model_dump(),
            "test_passed": True,
        }
    )
    assert update["status"] == "escalated"
    assert "push rejected" in str(update["failure_reason"])
    assert update["trace_events"][-1].event_type == "error"


@pytest.mark.asyncio
async def test_escalation_agent_returns_human_review_reason(tmp_path: Path) -> None:
    agent = EscalationAgent(_services(tmp_path, FakeLLM([]), FakeSandbox([])))
    update = await agent(
        {
            "incident_id": "incident-1",
            "attempt_count": 2,
            "failure_reason": "Unsafe patch",
        }
    )
    assert update["status"] == "escalated"
    assert update["failure_reason"] == "Unsafe patch"
    assert update["trace_events"][0].event_type == "node_end"


@pytest.mark.asyncio
async def test_patcher_applies_search_replace_edits(tmp_path: Path) -> None:
    repo = make_repo(tmp_path)
    llm = FakeLLM(
        [
            PatchPlan(
                edits=[
                    SearchReplaceEdit(
                        path="app/orders.py",
                        search='code = promo["code"]',
                        replace='code = promo["code"] if promo else ""',
                    )
                ],
                summary="default promo",
                confidence=0.92,
            )
        ]
    )
    agent = PatcherAgent(_services(tmp_path, llm, FakeSandbox([])))
    state: IncidentState = {
        "incident_id": "incident-1",
        "repo_path": str(repo),
        "root_cause_hypothesis": _hypothesis().model_dump(),
        "attempt_count": 0,
        "max_attempts": 3,
        "baseline_captured": True,
    }

    update = await agent(state)

    assert update["files_changed"] == ["app/orders.py"]
    assert update["patch_diff"] is not None
    assert 'code = promo["code"] if promo else ""' in (
        repo / "app" / "orders.py"
    ).read_text(encoding="utf-8")


@pytest.mark.asyncio
async def test_patcher_rejects_unmatched_search_replace_edit(tmp_path: Path) -> None:
    repo = make_repo(tmp_path)
    llm = FakeLLM(
        [
            PatchPlan(
                edits=[
                    SearchReplaceEdit(
                        path="app/orders.py",
                        search="this line does not exist",
                        replace="replacement",
                    )
                ],
                summary="bad edit",
                confidence=0.4,
            )
        ]
    )
    agent = PatcherAgent(_services(tmp_path, llm, FakeSandbox([])))
    state: IncidentState = {
        "incident_id": "incident-1",
        "repo_path": str(repo),
        "root_cause_hypothesis": _hypothesis().model_dump(),
        "attempt_count": 0,
        "max_attempts": 3,
        "baseline_captured": True,
    }

    update = await agent(state)

    assert update["patch_diff"] is None
    assert "Search/replace patch rejected" in str(update["failure_reason"])
    assert update["trace_events"][-1].event_type == "error"


@pytest.mark.asyncio
async def test_llm_surfaces_structured_validation_detail(tmp_path: Path) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {"content": '{"diff": ""}'},
                        "finish_reason": "stop",
                    }
                ]
            },
        )

    client = OpenAICompatibleLLM(
        api_key="test-key",
        model="test-model",
        base_url="http://localhost/v1",
        timeout_seconds=30,
        max_output_tokens=4096,
        http_client=httpx.AsyncClient(
            base_url="http://localhost/v1",
            transport=httpx.MockTransport(handler),
        ),
    )
    try:
        await client.complete_json(
            system_prompt="Return JSON.",
            user_prompt="say hi",
            response_model=PatchPlan,
        )
    except LLMError as exc:
        assert "invalid structured output" in str(exc)
        assert "summary" in str(exc)
        assert "confidence" in str(exc)
    else:
        raise AssertionError("expected LLMError")
    finally:
        await client.aclose()


@pytest.mark.asyncio
async def test_llm_feeds_validation_error_back_into_the_retry() -> None:
    payloads: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        payloads.append(body)
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {"content": '{"diff": ""}'},
                        "finish_reason": "stop",
                    }
                ]
            },
        )

    client = OpenAICompatibleLLM(
        api_key="test-key",
        model="test-model",
        base_url="http://localhost/v1",
        timeout_seconds=30,
        max_output_tokens=4096,
        http_client=httpx.AsyncClient(
            base_url="http://localhost/v1",
            transport=httpx.MockTransport(handler),
        ),
    )
    try:
        await client.complete_json(
            system_prompt="Return JSON.",
            user_prompt="say hi",
            response_model=PatchPlan,
        )
    except LLMError:
        pass
    else:
        raise AssertionError("expected LLMError")
    finally:
        await client.aclose()

    assert len(payloads) == 3
    retry_messages = payloads[1]["messages"]
    correction = str(retry_messages[-1]["content"])
    assert "validation error" in correction
    assert "summary" in correction


@pytest.mark.asyncio
async def test_llm_grows_token_budget_when_json_is_truncated() -> None:
    payloads: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        payloads.append(body)
        if len(payloads) == 1:
            # Cut mid-string but reported as a normal stop.
            return httpx.Response(
                200,
                json={
                    "choices": [
                        {
                            "message": {"content": '{"diff": "--- a/app/orders.py\n'},
                            "finish_reason": "stop",
                        }
                    ]
                },
            )
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {
                            "content": '{"diff": "x", "summary": "ok", "confidence": 0.5}'
                        },
                        "finish_reason": "stop",
                    }
                ]
            },
        )

    client = OpenAICompatibleLLM(
        api_key="test-key",
        model="test-model",
        base_url="http://localhost/v1",
        timeout_seconds=30,
        max_output_tokens=4096,
        http_client=httpx.AsyncClient(
            base_url="http://localhost/v1",
            transport=httpx.MockTransport(handler),
        ),
    )
    try:
        plan = await client.complete_json(
            system_prompt="Return JSON.",
            user_prompt="say hi",
            response_model=PatchPlan,
        )
    finally:
        await client.aclose()

    assert plan.summary == "ok"
    assert payloads[1]["max_tokens"] > payloads[0]["max_tokens"]


@pytest.mark.asyncio
async def test_llm_retries_gateway_timeout_status() -> None:
    calls: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(1)
        if len(calls) < 3:
            return httpx.Response(524, text="<html>timeout</html>")
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {
                            "content": '{"diff": "x", "summary": "ok", "confidence": 0.5}'
                        },
                        "finish_reason": "stop",
                    }
                ]
            },
        )

    client = OpenAICompatibleLLM(
        api_key="test-key",
        model="test-model",
        base_url="http://localhost/v1",
        timeout_seconds=30,
        max_output_tokens=4096,
        http_client=httpx.AsyncClient(
            base_url="http://localhost/v1",
            transport=httpx.MockTransport(handler),
        ),
    )
    try:
        plan = await client.complete_json(
            system_prompt="Return JSON.",
            user_prompt="say hi",
            response_model=PatchPlan,
        )
    finally:
        await client.aclose()

    assert plan.summary == "ok"
    assert len(calls) == 3


@pytest.mark.asyncio
async def test_patcher_surfaces_validation_detail_on_invalid_output(tmp_path: Path) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {"content": '{"diff": ""}'},
                        "finish_reason": "stop",
                    }
                ]
            },
        )

    settings = phase3_settings(tmp_path)
    repo = make_repo(tmp_path)
    llm = OpenAICompatibleLLM(
        api_key="test-key",
        model="test-model",
        base_url="http://localhost/v1",
        timeout_seconds=30,
        max_output_tokens=4096,
        http_client=httpx.AsyncClient(
            base_url="http://localhost/v1",
            transport=httpx.MockTransport(handler),
        ),
    )
    services = AgentServices(
        settings=settings,
        config=fake_config(),
        llm=llm,
        publisher=RecordingPublisher(),
        git=GitOps(settings),
        sandbox=FakeSandbox([]),
    )
    agent = PatcherAgent(services)
    state: IncidentState = {
        "incident_id": "incident-1",
        "repo_path": str(repo),
        "root_cause_hypothesis": _hypothesis().model_dump(),
        "attempt_count": 0,
        "max_attempts": 3,
        "baseline_captured": True,
    }
    with pytest.raises(AgentError, match="Patcher LLM failed"):
        await agent(state)
