"""Phase 5 fault-tolerance coverage: unreproducible bugs and LLM retries."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, cast

import httpx
import pytest

from app.agents.common import AgentServices
from app.agents.escalation import EscalationAgent
from app.agents.llm import OpenAICompatibleLLM
from app.agents.models import ReproPlan, RootCauseHypothesis
from app.agents.reproducer import ReproducerAgent
from app.orchestrator.state import IncidentState
from app.tools.git_ops import GitOps
from tests.helpers_phase3 import (
    FakeLLM,
    FakeSandbox,
    RecordingPublisher,
    fake_config,
    make_repo,
    phase3_settings,
    sandbox_result,
)


def _services(tmp_path: Path, llm: Any, sandbox: Any) -> AgentServices:
    settings = phase3_settings(tmp_path)
    return AgentServices(
        settings=settings,
        config=fake_config(),
        llm=llm,
        publisher=RecordingPublisher(),
        git=GitOps(settings),
        sandbox=sandbox,
    )


@pytest.mark.asyncio
async def test_unreproducible_bug_escalates_for_needs_human_repro(
    tmp_path: Path,
) -> None:
    repo = make_repo(tmp_path)
    llm = FakeLLM(
        [
            ReproPlan(
                test_path="tests/test_repro.py",
                test_code="def test_does_not_reproduce():\n    assert True\n",
                summary="passing test does not reproduce the bug",
            )
        ]
    )
    sandbox = FakeSandbox([sandbox_result(0, stdout="1 passed")])
    services = _services(tmp_path, llm, sandbox)
    state: IncidentState = {
        "incident_id": "incident-needs-repro",
        "repo_path": str(repo),
        "root_cause_hypothesis": {
            "summary": "Missing promo crashes",
            "root_cause": "promo is optional",
            "suspected_files": ["app/orders.py"],
            "evidence": [],
            "fix_strategy": "default promo",
            "confidence": 0.8,
        },
    }

    update = await ReproducerAgent(services)(state)
    assert update["repro_verified"] is False
    assert update["status"] == "escalated"
    assert "did not fail" in str(update["failure_reason"])
    assert [event.event_type for event in update["trace_events"]].count("error") >= 1

    escalated = await EscalationAgent(services)(cast(IncidentState, {**state, **update}))
    assert escalated["status"] == "escalated"
    assert update["failure_reason"] == escalated["failure_reason"]
    assert escalated["trace_events"][0].node == "escalate"


@pytest.mark.asyncio
async def test_llm_rate_limit_and_timeout_recover_with_retries() -> None:
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if calls == 1:
            return httpx.Response(429, json={"error": "rate limited"})
        if calls == 2:
            raise httpx.ReadTimeout("timed out", request=request)
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {
                            "content": json.dumps(
                                {
                                    "summary": "fixed",
                                    "root_cause": "missing promo",
                                    "suspected_files": ["app/orders.py"],
                                    "evidence": [],
                                    "fix_strategy": "default promo",
                                    "confidence": 0.9,
                                }
                            )
                        }
                    }
                ]
            },
        )

    http = httpx.AsyncClient(
        transport=httpx.MockTransport(handler),
        base_url="https://llm.example.com/v1",
    )
    client = OpenAICompatibleLLM(
        api_key="secret",
        model="test-model",
        base_url="https://llm.example.com/v1",
        timeout_seconds=1,
        max_output_tokens=128,
        http_client=http,
    )
    try:
        result = await client.complete_json(
            system_prompt="system",
            user_prompt="user",
            response_model=RootCauseHypothesis,
        )
    finally:
        await http.aclose()

    assert calls == 3
    assert result.confidence == 0.9


@pytest.mark.asyncio
async def test_llm_transient_failures_escalate_after_bounded_retries(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(429, json={"error": "rate limited"})

    async def no_sleep(_seconds: float) -> None:
        return None

    monkeypatch.setattr("asyncio.sleep", no_sleep)
    http = httpx.AsyncClient(
        transport=httpx.MockTransport(handler),
        base_url="https://llm.example.com/v1",
    )
    client = OpenAICompatibleLLM(
        api_key="secret",
        model="test-model",
        base_url="https://llm.example.com/v1",
        timeout_seconds=1,
        max_output_tokens=128,
        http_client=http,
    )
    try:
        with pytest.raises(Exception, match="LLM unavailable after transport retries"):
            await client.complete_json(
                system_prompt="system",
                user_prompt="user",
                response_model=RootCauseHypothesis,
            )
    finally:
        await http.aclose()

    assert calls == 9
