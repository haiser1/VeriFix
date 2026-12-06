from __future__ import annotations

from typing import Any

import pytest

from app.ingestion.parsers import PayloadParseError, parse_payload
from app.ingestion.scrubber import scrub_json


def test_parses_sentry_event(sentry_payload: dict[str, Any]) -> None:
    draft = parse_payload(scrub_json(sentry_payload))

    assert draft.source == "sentry"
    assert draft.exception_type == "TypeError"
    assert "NoneType" in draft.error_summary
    assert draft.service_name == "orders-api"
    assert draft.environment == "production"
    assert draft.trace_id == "4bf92f3577b34da6a3ce929d0e0e4736"
    assert len(draft.frames) == 3
    assert all(frame.in_app for frame in draft.frames)
    assert draft.frames[-1].filename == "app/billing.py"
    assert "TypeError" in draft.stack_trace


def test_parses_otlp_event(otel_payload: dict[str, Any]) -> None:
    draft = parse_payload(otel_payload)

    assert draft.source == "otel"
    assert draft.exception_type == "TypeError"
    assert "NoneType" in draft.error_summary
    assert draft.service_name == "orders-api"
    assert draft.environment == "production"
    assert draft.trace_id == "4bf92f3577b34da6a3ce929d0e0e4736"
    assert [frame.function for frame in draft.frames] == [
        "create_order_endpoint",
        "create_order",
        "apply_promo",
    ]
    assert all(frame.in_app for frame in draft.frames)


def test_rejects_unknown_payload() -> None:
    with pytest.raises(PayloadParseError):
        parse_payload({"hello": "world"})


def test_rejects_sentry_payload_without_exception() -> None:
    with pytest.raises(PayloadParseError):
        parse_payload({"event": {"message": "no stack here"}})
