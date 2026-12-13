from __future__ import annotations

import asyncio
import json
from typing import Any

import httpx
import pytest
from langgraph.checkpoint.memory import InMemorySaver
from pydantic import SecretStr

from app.agents.llm import (
    LLMError,
    LLMNotConfigured,
    OpenAICompatibleLLM,
    build_llm,
)
from app.agents.models import ReproPlan, RootCauseHypothesis
from app.config import LLMRuntime, Settings
from app.ingestion.scrubber import REDACTED
from app.orchestrator.checkpointer import open_checkpointer, psycopg_connection_url
from app.orchestrator.events import (
    NullEventPublisher,
    RedisEventPublisher,
    incident_channel,
)
from app.orchestrator.state import event_list, make_event
from tests.helpers_phase3 import fake_config


class FakeRedis:
    def __init__(self, *, fail: bool = False) -> None:
        self.fail = fail
        self.published: list[tuple[str, str]] = []

    async def publish(self, channel: str, message: str) -> int:
        if self.fail:
            raise RuntimeError("redis unavailable")
        self.published.append((channel, message))
        return 1


def test_make_event_scrubs_data_and_returns_reducer_list() -> None:
    event = make_event(
        incident_id="incident-1",
        node="triage",
        event_type="tool_result",
        message="token ghp_1234567890abcdefghijklmnop",
        data={"password": "super-secret", "safe": "value"},
    )

    assert event.incident_id == "incident-1"
    assert event.event_type == "tool_result"
    assert "ghp_" not in event.message
    assert event.data["password"] == REDACTED
    assert event.data["safe"] == "value"
    assert event_list(event) == [event]


@pytest.mark.asyncio
async def test_redis_publisher_publishes_json_and_never_raises() -> None:
    redis = FakeRedis()
    publisher = RedisEventPublisher(redis)
    event = make_event(
        incident_id="incident-1",
        node="verifier",
        event_type="retry",
        message="Retrying patch",
        attempt=2,
    )

    await publisher.emit(event)

    assert len(redis.published) == 1
    channel, payload = redis.published[0]
    assert channel == incident_channel("incident-1")
    assert json.loads(payload)["attempt"] == 2

    await RedisEventPublisher(FakeRedis(fail=True)).emit(event)
    await RedisEventPublisher(None).emit(event)
    await NullEventPublisher().emit(event)


def test_psycopg_connection_url_conversion() -> None:
    assert (
        psycopg_connection_url(
            "postgresql+asyncpg://verifix:p%40ss@db.example.com:55432/verifix?sslmode=require"
        )
        == "postgresql://verifix:p%40ss@db.example.com:55432/verifix?sslmode=require"
    )
    assert (
        psycopg_connection_url("postgresql://user@localhost/db") == "postgresql://user@localhost/db"
    )
    with pytest.raises(ValueError, match="PostgreSQL"):
        psycopg_connection_url("sqlite+aiosqlite:///tmp/test.db")


@pytest.mark.asyncio
async def test_open_checkpointer_uses_memory_for_sqlite() -> None:
    settings = Settings(database_url="sqlite+aiosqlite://")
    async with open_checkpointer(settings) as saver:
        assert isinstance(saver, InMemorySaver)


def _llm_settings(**overrides: Any) -> Settings:
    values: dict[str, Any] = {
        "llm_timeout_seconds": 1,
        "llm_max_output_tokens": 128,
    }
    values.update(overrides)
    return Settings(**values)


def test_build_llm_fails_closed_without_configuration() -> None:
    settings = _llm_settings()
    runtime = LLMRuntime.from_settings(settings)
    with pytest.raises(LLMNotConfigured, match="provider"):
        build_llm(runtime, fake_config(llm_provider=None))
    with pytest.raises(LLMNotConfigured, match="model"):
        build_llm(runtime, fake_config(llm_model=None))
    with pytest.raises(LLMNotConfigured, match="API key"):
        build_llm(runtime, fake_config(llm_api_key=None))
    with pytest.raises(LLMNotConfigured, match="Unsupported"):
        build_llm(runtime, fake_config(llm_provider="unknown"))
    with pytest.raises(LLMNotConfigured, match="LLM_API_BASE"):
        build_llm(
            runtime,
            fake_config(llm_provider="openai_compatible", llm_api_key="key"),
        )


def test_build_llm_supports_ollama_without_key() -> None:
    client = build_llm(
        LLMRuntime.from_settings(_llm_settings()),
        fake_config(
            llm_provider="ollama",
            llm_model="qwen2.5-coder",
            llm_api_key=None,
        ),
    )
    assert isinstance(client, OpenAICompatibleLLM)
    assert str(client._client.base_url) == "http://localhost:11434/v1/"


@pytest.mark.asyncio
async def test_llm_client_parses_fenced_json_and_scrubs_prompt() -> None:
    captured: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["payload"] = json.loads(request.content)
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {
                            "content": (
                                "```json\n"
                                '{"summary":"fixed","root_cause":"missing promo",'
                                '"suspected_files":["app/orders.py"],"evidence":[],'
                                '"fix_strategy":"default promo","confidence":0.9}'
                                "\n```"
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
        api_key="secret-key",
        model="test-model",
        base_url="https://llm.example.com/v1",
        timeout_seconds=1,
        max_output_tokens=128,
        http_client=http,
    )
    try:
        result = await client.complete_json(
            system_prompt="system prompt",
            user_prompt="Authorization: Bearer abcdefghijklmnop",
            response_model=RootCauseHypothesis,
        )
    finally:
        await http.aclose()

    assert result.confidence == 0.9
    payload = captured["payload"]
    assert payload["model"] == "test-model"
    assert payload["max_tokens"] == 128
    assert payload["response_format"] == {"type": "json_object"}
    assert "schema" in payload["messages"][0]["content"].lower()
    assert "[REDACTED_TOKEN]" in payload["messages"][1]["content"]


@pytest.mark.asyncio
async def test_llm_client_surfaces_invalid_structured_output() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"choices": [{"message": {"content": "no json"}}]})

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
        with pytest.raises(LLMError, match="invalid structured output"):
            await client.complete_json(
                system_prompt="system",
                user_prompt="user",
                response_model=ReproPlan,
            )
    finally:
        await http.aclose()


@pytest.mark.asyncio
async def test_llm_client_retries_invalid_structured_output(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        content = (
            "no json"
            if calls == 1
            else json.dumps(
                {
                    "test_path": "tests/test_repro.py",
                    "test_code": "def test_repro():\n    assert False\n",
                    "summary": "repro",
                }
            )
        )
        return httpx.Response(200, json={"choices": [{"message": {"content": content}}]})

    async def no_sleep(_seconds: float) -> None:
        return None

    monkeypatch.setattr(asyncio, "sleep", no_sleep)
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
            response_model=ReproPlan,
        )
    finally:
        await http.aclose()

    assert result.test_path == "tests/test_repro.py"
    assert calls == 2


@pytest.mark.asyncio
async def test_llm_client_increases_output_budget_after_truncation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    budgets: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        budgets.append(json.loads(request.content)["max_tokens"])
        if len(budgets) == 1:
            return httpx.Response(
                200,
                json={
                    "choices": [
                        {
                            "finish_reason": "length",
                            "message": {"content": ""},
                        }
                    ]
                },
            )
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "finish_reason": "stop",
                        "message": {
                            "content": json.dumps(
                                {
                                    "test_path": "tests/test_repro.py",
                                    "test_code": "def test_repro():\n    assert False\n",
                                    "summary": "repro",
                                }
                            )
                        },
                    }
                ]
            },
        )

    async def no_sleep(_seconds: float) -> None:
        return None

    monkeypatch.setattr(asyncio, "sleep", no_sleep)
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
            response_model=ReproPlan,
        )
    finally:
        await http.aclose()

    assert result.test_path == "tests/test_repro.py"
    assert budgets == [128, 256]


@pytest.mark.asyncio
async def test_llm_client_does_not_retry_permanent_errors() -> None:
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(401, json={"error": "bad key"})

    http = httpx.AsyncClient(
        transport=httpx.MockTransport(handler),
        base_url="https://llm.example.com/v1",
    )
    client = OpenAICompatibleLLM(
        api_key="wrong",
        model="test-model",
        base_url="https://llm.example.com/v1",
        timeout_seconds=1,
        max_output_tokens=128,
        http_client=http,
    )
    try:
        with pytest.raises(LLMError, match="HTTP 401"):
            await client.complete_json(
                system_prompt="system",
                user_prompt="user",
                response_model=ReproPlan,
            )
    finally:
        await http.aclose()
    assert calls == 1


def test_secret_str_guard_in_settings() -> None:
    settings = Settings(github_token=SecretStr("value"))
    assert settings.github_token is not None
    assert settings.github_token.get_secret_value() == "value"
