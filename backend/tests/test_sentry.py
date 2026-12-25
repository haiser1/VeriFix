from __future__ import annotations

import logging
from typing import Any

import sentry_sdk
from sentry_sdk.transport import Transport

from app.config import Settings
from app.core.logging_config import bind_log_context
from app.observability.sentry import configure_sentry


class _CaptureTransport(Transport):
    def __init__(self, options: dict[str, Any]) -> None:
        super().__init__(options)
        self.items: list[tuple[str, Any]] = []

    def capture_envelope(self, envelope: Any) -> None:
        for item in envelope.items:
            payload = item.payload.json if hasattr(item.payload, "json") else None
            self.items.append((item.headers.get("type", ""), payload))


def _configured_transport() -> _CaptureTransport:
    settings = Settings(
        sentry_dsn="https://abc123@o1.ingest.sentry.io/1",
        sentry_traces_sample_rate=0.0,
    )
    assert configure_sentry(settings) is True
    client = sentry_sdk.get_client()
    transport = _CaptureTransport(client.options)
    client.transport = transport
    return transport


def test_configure_sentry_is_disabled_without_dsn() -> None:
    assert configure_sentry(Settings(sentry_dsn="")) is False
    assert sentry_sdk.get_client().is_active() is False


def test_logs_reach_sentry_with_bound_context_and_secrets_scrubbed() -> None:
    transport = _configured_transport()

    with bind_log_context(request_id="req-1", incident_id="inc-2"):
        logging.getLogger("app.test").warning(
            "failed with token=ghp_1234567890abcdefghijklmnopqrstuvwx"
        )
    sentry_sdk.flush()

    entries = [
        entry
        for kind, payload in transport.items
        if kind == "log"
        for entry in payload["items"]
        if entry["body"].startswith("failed with")
    ]
    assert len(entries) == 1
    entry = entries[0]
    assert "ghp_1234567890abcdefghijklmnopqrstuvwx" not in entry["body"]
    assert entry["attributes"]["request_id"]["value"] == "req-1"
    assert entry["attributes"]["incident_id"]["value"] == "inc-2"
