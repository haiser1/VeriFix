from __future__ import annotations

import json
import logging
import sys
from typing import Any, cast

import httpx
import pytest
from fastapi import FastAPI

from app.core.logging_config import JsonFormatter, bind_log_context, safe_error


def _record(message: str, *, exc_info: Any = None) -> logging.LogRecord:
    return logging.LogRecord(
        name="test.logger",
        level=logging.ERROR,
        pathname=__file__,
        lineno=1,
        msg=message,
        args=(),
        exc_info=exc_info,
    )


def test_json_formatter_includes_context_and_exception() -> None:
    try:
        raise ValueError("boom")
    except ValueError:
        exc_info = sys.exc_info()

    with bind_log_context(
        request_id="req-123",
        incident_id="incident-1",
        run_id="run-1",
        component="tests",
    ):
        record = _record("failed", exc_info=exc_info)
        record.event = "test.failed"
        payload = json.loads(JsonFormatter(environment="test").format(record))

    assert payload["message"] == "failed"
    assert payload["level"] == "error"
    assert payload["environment"] == "test"
    assert payload["request_id"] == "req-123"
    assert payload["incident_id"] == "incident-1"
    assert payload["run_id"] == "run-1"
    assert payload["component"] == "tests"
    assert payload["event"] == "test.failed"
    assert payload["exception"]["type"] == "ValueError"
    assert "boom" in payload["exception"]["stacktrace"]


def test_json_formatter_redacts_secret_shapes() -> None:
    record = _record("failed with ghp_1234567890abcdefghijklmnopqrstuvwx")
    payload = json.loads(JsonFormatter(environment="test").format(record))

    assert "ghp_1234567890abcdefghijklmnopqrstuvwx" not in payload["message"]
    assert "[REDACTED_GITHUB_TOKEN]" in payload["message"]


def test_safe_error_redacts_url_userinfo() -> None:
    message = safe_error("failed at https://user:ghp_secret@example.com/repo")

    assert "ghp_secret" not in message
    assert "user:ghp_secret@" not in message
    assert "[REDACTED]@" in message


@pytest.mark.asyncio
async def test_request_id_is_echoed(client: httpx.AsyncClient) -> None:
    response = await client.get("/healthz", headers={"X-Request-ID": "req-client-1"})

    assert response.status_code == 200
    assert response.headers["X-Request-ID"] == "req-client-1"


@pytest.mark.asyncio
async def test_invalid_request_id_is_replaced(client: httpx.AsyncClient) -> None:
    response = await client.get("/healthz", headers={"X-Request-ID": "bad id"})

    assert response.status_code == 200
    assert response.headers["X-Request-ID"] != "bad id"
    assert len(response.headers["X-Request-ID"]) == 32


@pytest.mark.asyncio
async def test_validation_failure_logs_actionable_reason(
    client: httpx.AsyncClient,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.WARNING, logger="app.request")

    response = await client.post(
        "/api/v1/projects",
        json={
            "name": "Demo",
            "repo_url": "github.com/acme/demo",
            "confidence_threshold": 2,
            "test_command_override": "super-secret-value",
        },
    )

    assert response.status_code == 422
    record = cast(
        Any,
        next(item for item in caplog.records if item.msg == "request.validation_failed"),
    )
    assert record.event == "http.validation_failed"
    assert record.validation_error_count >= 1
    assert any(item["loc"][-1] == "confidence_threshold" for item in record.validation_errors)
    assert record.body_keys == [
        "confidence_threshold",
        "name",
        "repo_url",
        "test_command_override",
    ]
    assert "super-secret-value" not in str(record.__dict__)


@pytest.mark.asyncio
async def test_unhandled_exception_returns_500_and_logs(
    test_app: FastAPI,
    caplog: pytest.LogCaptureFixture,
) -> None:
    @test_app.get("/boom")
    async def boom() -> None:
        raise RuntimeError("kaboom")

    caplog.set_level(logging.ERROR, logger="app.main")
    transport = httpx.ASGITransport(app=test_app, raise_app_exceptions=False)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as local_client:
        response = await local_client.get("/boom")

    assert response.status_code == 500
    assert response.json() == {"detail": "Internal Server Error"}
    record = cast(
        Any,
        next(item for item in caplog.records if item.msg == "request.unhandled_exception"),
    )
    assert record.event == "http.unhandled_exception"
    assert record.exc_info is not None


@pytest.mark.asyncio
async def test_webhook_failure_logs_without_payload_values(
    client: httpx.AsyncClient,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.INFO, logger="app.api.webhooks")

    response = await client.post(
        "/api/v1/webhooks/ingest",
        json={"action": "created", "data": {"secret": "should-not-be-logged"}},
    )

    assert response.status_code in {401, 422}
    events = {item.event for item in caplog.records if hasattr(item, "event")}
    assert "webhook.received" in events
    assert "should-not-be-logged" not in caplog.text
