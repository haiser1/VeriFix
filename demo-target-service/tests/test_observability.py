from __future__ import annotations

import importlib
import logging

import sentry_sdk
from fastapi.testclient import TestClient
from sentry_sdk.integrations.logging import LoggingIntegration
from sentry_sdk.transport import Transport

from app.observability import DEFAULT_RELEASE, init_sentry


class CaptureTransport(Transport):
    def __init__(self) -> None:
        super().__init__()
        self.events: list[dict] = []
        self.logs: list[dict] = []

    def capture_envelope(self, envelope) -> None:
        for item in envelope.items:
            if item.headers.get("type") == "event":
                self.events.append(item.payload.json)
            elif item.headers.get("type") == "log":
                self.logs.append(item.payload.json)


def test_init_sentry_is_noop_without_dsn(monkeypatch) -> None:
    calls: list[dict[str, object]] = []
    monkeypatch.setattr(
        sentry_sdk, "init", lambda **kwargs: calls.append(kwargs)
    )

    assert init_sentry({}) is False
    assert init_sentry({"SENTRY_DSN": "   "}) is False
    assert calls == []


def test_init_sentry_configures_fastapi_integration(monkeypatch) -> None:
    calls: list[dict[str, object]] = []
    monkeypatch.setattr(
        sentry_sdk, "init", lambda **kwargs: calls.append(kwargs)
    )

    enabled = init_sentry(
        {
            "SENTRY_DSN": "https://public@example.com/1",
            "SENTRY_TRACES_SAMPLE_RATE": "0.25",
            "DEMO_ENV": "staging",
        }
    )

    assert enabled is True
    assert len(calls) == 1
    assert calls[0]["dsn"] == "https://public@example.com/1"
    assert calls[0]["environment"] == "staging"
    assert calls[0]["release"] == DEFAULT_RELEASE
    assert calls[0]["traces_sample_rate"] == 0.25
    assert calls[0]["data_collection"] == {
        "user_info": False,
        "http_bodies": [],
    }
    assert calls[0]["max_request_body_size"] == "never"
    integrations = calls[0]["integrations"]
    assert isinstance(integrations, list)
    assert len(integrations) == 1
    assert isinstance(integrations[0], LoggingIntegration)


def test_init_sentry_prefers_explicit_environment_and_clamps_rate(
    monkeypatch,
) -> None:
    calls: list[dict[str, object]] = []
    monkeypatch.setattr(
        sentry_sdk, "init", lambda **kwargs: calls.append(kwargs)
    )

    assert (
        init_sentry(
            {
                "SENTRY_DSN": "https://public@example.com/1",
                "SENTRY_ENVIRONMENT": "canary",
                "DEMO_ENV": "staging",
                "SENTRY_RELEASE": "orders-api@2.0.0",
                "SENTRY_TRACES_SAMPLE_RATE": "2.5",
            }
        )
        is True
    )
    assert calls[0]["environment"] == "canary"
    assert calls[0]["release"] == "orders-api@2.0.0"
    assert calls[0]["traces_sample_rate"] == 1.0


def test_init_sentry_falls_back_to_vercel_environment(monkeypatch) -> None:
    calls: list[dict[str, object]] = []
    monkeypatch.setattr(
        sentry_sdk, "init", lambda **kwargs: calls.append(kwargs)
    )

    assert (
        init_sentry(
            {
                "SENTRY_DSN": "https://public@example.com/1",
                "VERCEL_ENV": "preview",
            }
        )
        is True
    )
    assert calls[0]["environment"] == "preview"
    assert calls[0]["traces_sample_rate"] == 0.1


def test_standard_logging_is_sent_to_sentry(monkeypatch) -> None:
    transport = CaptureTransport()
    real_init = sentry_sdk.init

    def init_with_transport(**kwargs: object) -> None:
        real_init(**kwargs, transport=transport)

    monkeypatch.setattr(sentry_sdk, "init", init_with_transport)
    try:
        assert (
            init_sentry(
                {
                    "SENTRY_DSN": "https://public@example.com/1",
                    "SENTRY_ENVIRONMENT": "test",
                }
            )
            is True
        )
        test_logger = logging.getLogger("app.demo.test")
        test_logger.setLevel(logging.INFO)
        test_logger.info("order accepted %s", "ord_test")
        sentry_sdk.flush(timeout=5)
    finally:
        sentry_sdk.get_client().close()

    assert len(transport.logs) == 1
    items = transport.logs[0]["items"]
    assert any(
        item["level"] == "info" and item["body"] == "order accepted ord_test"
        for item in items
    )


def test_init_sentry_fails_open(monkeypatch) -> None:
    def explode(**kwargs: object) -> None:
        raise RuntimeError("bad dsn")

    monkeypatch.setattr(sentry_sdk, "init", explode)

    assert init_sentry({"SENTRY_DSN": "not-a-dsn"}) is False


def test_unhandled_fastapi_exception_is_captured(monkeypatch) -> None:
    monkeypatch.delenv("SENTRY_DSN", raising=False)
    transport = CaptureTransport()
    real_init = sentry_sdk.init

    def init_with_transport(**kwargs: object) -> None:
        real_init(**kwargs, transport=transport)

    monkeypatch.setattr(sentry_sdk, "init", init_with_transport)
    try:
        assert (
            init_sentry(
                {
                    "SENTRY_DSN": "https://public@example.com/1",
                    "SENTRY_ENVIRONMENT": "test",
                }
            )
            is True
        )
        import app.main as main_module

        main_module = importlib.reload(main_module)
        client = TestClient(main_module.app, raise_server_exceptions=False)

        response = client.post(
            "/api/orders",
            json={
                "customer_id": "cust_42",
                "items": [
                    {
                        "sku": "sku_widget",
                        "quantity": 1,
                        "unit_price_cents": 1999,
                    }
                ],
            },
        )
    finally:
        sentry_sdk.get_client().close()

    assert response.status_code == 500
    assert response.json() == {"detail": "Internal Server Error"}
    assert len(transport.events) == 1
    event = transport.events[0]
    values = event.get("exception", {}).get("values", [])
    assert values[0]["type"] == "TypeError"
    assert "data" not in event.get("request", {})
