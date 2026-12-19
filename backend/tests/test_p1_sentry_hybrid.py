from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import httpx
import pytest

from app.api.webhooks import _prepare_tenant_payload
from app.tools.observability import ObservabilityTools
from tests.helpers_phase3 import fake_config, phase3_settings


@pytest.mark.asyncio
async def test_sentry_enrichment_uses_stored_event_id_and_merges_context() -> None:
    captured: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(request)
        return httpx.Response(
            200,
            json={
                "eventID": "evt-1",
                "entries": [
                    {
                        "type": "breadcrumbs",
                        "data": {"values": [{"category": "query", "message": "SELECT 1"}]},
                    },
                    {
                        "type": "request",
                        "data": {"url": "https://orders.example/api", "method": "POST"},
                    },
                    {
                        "type": "exception",
                        "data": {
                            "values": [
                                {
                                    "type": "TypeError",
                                    "value": "boom",
                                    "stacktrace": {
                                        "frames": [
                                            {
                                                "filename": "app/orders.py",
                                                "function": "create_order",
                                                "lineNo": 42,
                                                "inApp": True,
                                                "context": [
                                                    [41, "def create_order():"],
                                                    [42, "promo = request.promo['code']"],
                                                ],
                                            }
                                        ]
                                    },
                                }
                            ]
                        },
                    },
                ],
                "release": {"version": "v2", "lastCommit": {"id": "abc123"}},
                "tags": [{"key": "environment", "value": "production"}],
            },
        )

    snapshot = {
        "resource": "event_alert",
        "org_slug": "acme",
        "issue_id": "123",
        "event_id": "evt-1",
        "api_base": "https://us.sentry.io/api/0",
        "frames": [
            {
                "filename": "app/orders.py",
                "function": "create_order",
                "lineno": 42,
                "in_app": True,
                "context_line": "promo = request.promo['code']  # {snip}",
            }
        ],
        "tags": [{"key": "service", "value": "orders-api"}],
        "enrichment_required": False,
    }
    config = fake_config(
        observability_api_url="https://sentry.io/api/0",
        observability_token="sentry-token",
    )
    http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    tools = ObservabilityTools(
        phase3_settings(Path("/tmp")),
        config,
        sentry_snapshot=snapshot,
        http_client=http,
    )
    try:
        result = await tools.enrich_sentry_context()
    finally:
        await tools.aclose()
        await http.aclose()

    assert len(captured) == 1
    assert captured[0].url.path == "/api/0/organizations/acme/issues/123/events/evt-1/"
    assert captured[0].url.params["collapse"] == "adjacentEvents"
    assert captured[0].headers["Authorization"] == "Bearer sentry-token"
    assert result["frames"][0]["context_line"] == "promo = request.promo['code']"
    assert result["breadcrumbs"][0]["message"] == "SELECT 1"
    assert result["request"]["url"] == "https://orders.example/api"
    assert result["release"]["lastCommit"]["id"] == "abc123"
    assert result["release"]["version"] == "v2"
    tag_keys = {tag["key"] for tag in result["tags"]}
    assert tag_keys == {"service", "environment"}
    assert result["enriched"] is True


@pytest.mark.asyncio
async def test_sentry_enrichment_falls_back_to_latest_event_without_bare_api0() -> None:
    captured: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(request)
        return httpx.Response(
            200,
            json={
                "eventID": "latest-evt",
                "entries": [
                    {
                        "type": "exception",
                        "data": {
                            "values": [
                                {
                                    "type": "KeyError",
                                    "value": "missing",
                                    "stacktrace": {
                                        "frames": [
                                            {
                                                "filename": "app/orders.py",
                                                "function": "create_order",
                                                "lineno": 42,
                                                "in_app": True,
                                                "context_line": "promo = request.promo['code']",
                                            }
                                        ]
                                    },
                                }
                            ]
                        },
                    }
                ],
            },
        )

    snapshot = {
        "resource": "issue",
        "org_slug": "acme",
        "issue_id": "123",
        "enrichment_required": True,
        "frames": [],
    }
    config = fake_config(
        observability_api_url="https://sentry.io/api/0",
        observability_token="sentry-token",
    )
    http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    tools = ObservabilityTools(
        phase3_settings(Path("/tmp")),
        config,
        sentry_snapshot=snapshot,
        http_client=http,
    )
    try:
        result = await tools.enrich_sentry_context()
    finally:
        await tools.aclose()
        await http.aclose()

    assert captured[0].url.path == "/api/0/organizations/acme/issues/123/events/latest/"
    assert captured[0].url.params["collapse"] == "adjacentEvents"
    assert result["frames"][0]["filename"] == "app/orders.py"
    assert result["frames"][0]["lineno"] == 42
    assert result["exception_type"] == "KeyError"
    assert result["enrichment_required"] is False


@pytest.mark.asyncio
async def test_sentry_enrichment_errors_preserve_baseline_snapshot() -> None:
    baseline = {
        "resource": "event_alert",
        "org_slug": "acme",
        "issue_id": "123",
        "event_id": "evt-1",
        "api_base": "https://us.sentry.io/api/0",
        "frames": [
            {
                "filename": "app/orders.py",
                "function": "create_order",
                "lineno": 42,
                "in_app": True,
                "context_line": "promo = request.promo['code']",
            }
        ],
        "exception": {
            "values": [
                {
                    "type": "TypeError",
                    "value": "boom",
                    "stacktrace": {
                        "frames": [
                            {
                                "filename": "app/orders.py",
                                "function": "create_order",
                                "lineNo": 42,
                                "context": [[42, "promo = request.promo['code']"]],
                            }
                        ]
                    },
                }
            ]
        },
    }
    config = fake_config(
        observability_api_url="https://sentry.io/api/0",
        observability_token="sentry-token",
    )

    for status in (401, 403, 404, 302):
        calls: list[httpx.Request] = []

        def handler(
            request: httpx.Request,
            status_code: int = status,
            calls_log: list[httpx.Request] = calls,
        ) -> httpx.Response:
            calls_log.append(request)
            return httpx.Response(
                status_code,
                headers={"Location": "https://us.sentry.io/api/0/redirected"},
                text="not json",
            )

        http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        tools = ObservabilityTools(
            phase3_settings(Path("/tmp")),
            config,
            sentry_snapshot=baseline,
            http_client=http,
        )
        try:
            result = await tools.enrich_sentry_context()
        finally:
            await tools.aclose()
            await http.aclose()
        assert result == baseline
        assert len(calls) == 1

    def non_json(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text="<html>not json</html>")

    http = httpx.AsyncClient(transport=httpx.MockTransport(non_json))
    tools = ObservabilityTools(
        phase3_settings(Path("/tmp")),
        config,
        sentry_snapshot=baseline,
        http_client=http,
    )
    try:
        assert await tools.enrich_sentry_context() == baseline
    finally:
        await tools.aclose()
        await http.aclose()

    def timeout(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("timed out", request=request)

    http = httpx.AsyncClient(transport=httpx.MockTransport(timeout))
    tools = ObservabilityTools(
        phase3_settings(Path("/tmp")),
        config,
        sentry_snapshot=baseline,
        http_client=http,
    )
    try:
        assert await tools.enrich_sentry_context() == baseline
    finally:
        await tools.aclose()
        await http.aclose()


@pytest.mark.asyncio
async def test_sentry_event_alert_webhook_builds_baseline_snapshot() -> None:
    integration = SimpleNamespace(
        api_url="https://sentry.io/api/0",
        org_slug="",
    )
    payload = {
        "action": "triggered",
        "installation": {"uuid": "install-1"},
        "data": {
            "event": {
                "event_id": "evt-9",
                "issue_id": "456",
                "issue_url": "https://de.sentry.io/api/0/organizations/acme/issues/456/",
                "title": "TypeError: boom",
                "culprit": "app/orders.py in create_order",
                "release": "orders@1.2.3",
                "tags": {"service": "orders-api", "environment": "production"},
                "request": {"url": "/api/orders", "method": "POST"},
                "exception": {
                    "values": [
                        {
                            "type": "TypeError",
                            "value": "boom",
                            "stacktrace": {
                                "frames": [
                                    {
                                        "filename": "app/orders.py",
                                        "function": "create_order",
                                        "lineno": 42,
                                        "in_app": True,
                                        "context_line": "promo = request.promo['code']",
                                    }
                                ]
                            },
                        }
                    ]
                },
            }
        },
    }

    result = await _prepare_tenant_payload(
        cast(Any, None),
        payload,
        "event_alert",
        cast(Any, integration),
    )
    assert result is not None
    snapshot = result["sentry_snapshot"]
    assert snapshot["resource"] == "event_alert"
    assert snapshot["installation_uuid"] == "install-1"
    assert snapshot["org_slug"] == "acme"
    assert snapshot["issue_id"] == "456"
    assert snapshot["event_id"] == "evt-9"
    assert snapshot["api_base"] == "https://de.sentry.io/api/0"
    assert snapshot["api_host"] == "de.sentry.io"
    assert snapshot["frames"][0]["filename"] == "app/orders.py"
    assert snapshot["frames"][0]["lineno"] == 42
    assert snapshot["request"]["method"] == "POST"
    assert snapshot["tags"]["service"] == "orders-api"
    assert snapshot["title"] == "TypeError: boom"
    assert snapshot["culprit"] == "app/orders.py in create_order"
    assert snapshot["release"] == "orders@1.2.3"
    assert snapshot["enrichment_required"] is False
