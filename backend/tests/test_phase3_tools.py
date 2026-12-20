from __future__ import annotations

from pathlib import Path
from typing import Any

import httpx
import pytest

from app.agents.common import safe_relative_file
from app.tools.code_tools import CodeToolError, CodeTools
from app.tools.observability import ObservabilityError, ObservabilityTools
from tests.helpers_phase3 import fake_config, make_repo, phase3_settings


def test_code_tools_read_and_search_repository(tmp_path: Path) -> None:
    repo = make_repo(tmp_path)
    tools = CodeTools(repo, phase3_settings(tmp_path))

    snippet = tools.read_code_slice("app/orders.py", 1, 3)
    assert "create_order" in snippet
    assert "1: def create_order" in snippet

    refs = tools.search_symbol_refs("create_order")
    assert "app/orders.py" in refs
    assert "tests/test_orders.py" in refs

    evidence = tools.evidence_for_frames([{"filename": "app/orders.py", "lineno": 2}])
    assert "### app/orders.py" in evidence
    assert "code = promo" in evidence


def test_code_tools_find_local_imports(tmp_path: Path) -> None:
    repo = make_repo(tmp_path)
    tools = CodeTools(repo, phase3_settings(tmp_path))

    assert tools.related_files("tests/test_orders.py") == ["app/orders.py"]
    assert tools.related_files("app/orders.py") == []


def test_code_tools_reject_unsafe_paths(tmp_path: Path) -> None:
    repo = make_repo(tmp_path)
    tools = CodeTools(repo, phase3_settings(tmp_path))

    for path in ("../outside.py", "/etc/passwd", ".git/config", "app/../app/orders.py"):
        with pytest.raises(CodeToolError):
            tools.read_code_slice(path)
    with pytest.raises(CodeToolError):
        tools.read_code_slice("app/missing.py")
    with pytest.raises(CodeToolError):
        tools.search_symbol_refs("")


@pytest.mark.asyncio
async def test_code_tools_git_blame(tmp_path: Path) -> None:
    repo = make_repo(tmp_path)
    tools = CodeTools(repo, phase3_settings(tmp_path))

    blame = await tools.git_blame("app/orders.py", 1, 2)

    assert "create_order" in blame
    assert "Test User" in blame


def test_safe_relative_file(tmp_path: Path) -> None:
    repo = make_repo(tmp_path)
    assert safe_relative_file(str(repo), "app/orders.py") == "app/orders.py"
    assert safe_relative_file(str(repo), "../app/orders.py") is None
    assert safe_relative_file(str(repo), ".git/config") is None
    assert safe_relative_file(str(repo), "app/missing.py") is None


@pytest.mark.asyncio
async def test_observability_fetches_scrubbed_spans_and_logs() -> None:
    captured: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(request)
        if request.url.params.get("kind") == "spans":
            return httpx.Response(
                200,
                json=[
                    {
                        "name": "POST /api/orders",
                        "exception": "password=super-secret-value",
                    }
                ],
            )
        return httpx.Response(
            200,
            json={"logs": ["customer alice@example.com failed"]},
        )

    config = fake_config(
        observability_api_url="https://sentry.example.com/api/events",
        observability_token="observability-secret",
    )
    http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    tools = ObservabilityTools(phase3_settings(Path("/tmp")), config, http_client=http)
    try:
        spans = await tools.fetch_otel_spans("trace-123")
        logs = await tools.fetch_surrounding_logs("trace-123")
    finally:
        await tools.aclose()
        await http.aclose()

    assert spans[0]["name"] == "POST /api/orders"
    assert "[REDACTED_SECRET]" in spans[0]["exception"]
    assert "[REDACTED_EMAIL]" in logs
    assert all(
        request.headers["Authorization"] == "Bearer observability-secret" for request in captured
    )
    assert all(request.url.params["trace_id"] == "trace-123" for request in captured)


@pytest.mark.asyncio
async def test_observability_skips_sentry_api_base_url() -> None:
    calls: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(301, headers={"Location": "https://sentry.io/api/0/"})

    http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    tools = ObservabilityTools(
        phase3_settings(Path("/tmp")),
        fake_config(observability_api_url="https://sentry.io/api/0"),
        incident_payload={"error_summary": "incident payload fallback"},
        http_client=http,
    )
    try:
        assert await tools.fetch_otel_spans("trace-123") == []
        logs = await tools.fetch_surrounding_logs("trace-123")
    finally:
        await tools.aclose()
        await http.aclose()

    assert calls == []
    assert "incident payload fallback" in logs


@pytest.mark.asyncio
async def test_observability_reports_redirect_as_http_error() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(301, headers={"Location": "https://sentry.example.com/events"})

    http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    tools = ObservabilityTools(
        phase3_settings(Path("/tmp")),
        fake_config(observability_api_url="https://sentry.example.com/api/events"),
        http_client=http,
    )
    try:
        with pytest.raises(ObservabilityError, match="HTTP 301"):
            await tools.fetch_otel_spans("trace-123")
    finally:
        await tools.aclose()
        await http.aclose()


@pytest.mark.asyncio
async def test_observability_falls_back_to_incident_payload() -> None:
    tools = ObservabilityTools(
        phase3_settings(Path("/tmp")),
        fake_config(),
        incident_payload={"error_summary": "ghp_1234567890abcdefghijklmnop"},
    )
    try:
        assert await tools.fetch_otel_spans(None) == []
        logs = await tools.fetch_surrounding_logs(None)
    finally:
        await tools.aclose()

    assert "[REDACTED_GITHUB_TOKEN]" in logs


@pytest.mark.asyncio
async def test_observability_errors_are_bounded_and_surface() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(500, json={"message": "boom"})

    http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    tools = ObservabilityTools(
        phase3_settings(Path("/tmp")),
        fake_config(observability_api_url="https://sentry.example.com/api/events"),
        http_client=http,
    )
    try:
        with pytest.raises(ObservabilityError, match="after retries"):
            await tools.fetch_otel_spans("trace-123")
    finally:
        await tools.aclose()
        await http.aclose()


@pytest.mark.asyncio
async def test_observability_non_json_and_non_retryable_errors() -> None:
    responses = iter(
        [
            httpx.Response(200, text="not json"),
            httpx.Response(400, json={"message": "bad request"}),
        ]
    )
    captured: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append({"path": request.url.path})
        return next(responses)

    http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    tools = ObservabilityTools(
        phase3_settings(Path("/tmp")),
        fake_config(observability_api_url="https://sentry.example.com/api/events"),
        http_client=http,
    )
    try:
        with pytest.raises(ObservabilityError, match="non-JSON"):
            await tools.fetch_otel_spans("trace-123")
        with pytest.raises(ObservabilityError, match="HTTP 400"):
            await tools.fetch_otel_spans("trace-123")
    finally:
        await tools.aclose()
        await http.aclose()

    assert [item["path"] for item in captured] == ["/api/events", "/api/events"]


@pytest.mark.asyncio
async def test_sentry_enrichment_uses_the_stored_event_id() -> None:
    captured: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(str(request.url))
        return httpx.Response(
            200,
            json={
                "event_id": "abc123",
                "title": "TypeError",
                "release": "orders-api@1.4.3",
                "tags": {"environment": "production"},
                "entries": [
                    {
                        "type": "exception",
                        "data": {
                            "values": [
                                {
                                    "type": "TypeError",
                                    "stacktrace": {
                                        "frames": [
                                            {
                                                "filename": "app/orders.py",
                                                "function": "create_order",
                                                "lineno": 42,
                                                "in_app": True,
                                                "context_line": (
                                                    "promo_code = request.promo['code']"
                                                ),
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

    http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    tools = ObservabilityTools(
        phase3_settings(Path("/tmp")),
        fake_config(observability_api_url="https://sentry.io/api/0"),
        http_client=http,
    )
    snapshot = {
        "org_slug": "acme",
        "issue_id": "123456",
        "event_id": "abc123",
        "api_base": "https://sentry.io/api/0",
        "frames": [],
        "tags": {},
    }
    try:
        enriched = await tools.fetch_sentry_event(snapshot)
    finally:
        await tools.aclose()
        await http.aclose()

    assert captured == [
        "https://sentry.io/api/0/organizations/acme/issues/123456/events/abc123/"
        "?collapse=adjacentEvents"
    ]
    assert enriched["frames"][0]["filename"] == "app/orders.py"
    assert enriched["release"] == "orders-api@1.4.3"
    assert enriched["tags"]["environment"] == "production"
    assert enriched["enrichment_required"] is False


@pytest.mark.asyncio
async def test_sentry_enrichment_falls_back_to_latest_event() -> None:
    captured: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(str(request.url))
        return httpx.Response(200, json={"event_id": "zzz"})

    http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    tools = ObservabilityTools(
        phase3_settings(Path("/tmp")),
        fake_config(observability_api_url="https://sentry.io/api/0"),
        http_client=http,
    )
    snapshot = {
        "org_slug": "acme",
        "issue_id": "123456",
        "event_id": "",
        "api_base": "https://sentry.io/api/0",
        "frames": [],
    }
    try:
        await tools.fetch_sentry_event(snapshot)
    finally:
        await tools.aclose()
        await http.aclose()

    assert captured == [
        "https://sentry.io/api/0/organizations/acme/issues/123456/events/latest/"
        "?collapse=adjacentEvents"
    ]


@pytest.mark.asyncio
async def test_sentry_enrichment_keeps_snapshot_on_api_failure() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(403, json={"detail": "forbidden"})

    http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    tools = ObservabilityTools(
        phase3_settings(Path("/tmp")),
        fake_config(observability_api_url="https://sentry.io/api/0"),
        http_client=http,
    )
    snapshot = {
        "org_slug": "acme",
        "issue_id": "123456",
        "event_id": "abc123",
        "api_base": "https://sentry.io/api/0",
        "frames": [{"filename": "app/orders.py", "context_line": "promo = request.promo"}],
    }
    try:
        enriched = await tools.fetch_sentry_event(snapshot)
    finally:
        await tools.aclose()
        await http.aclose()

    assert enriched["frames"] == snapshot["frames"]


@pytest.mark.asyncio
async def test_sentry_enrichment_replaces_truncated_frames() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "entries": [
                    {
                        "type": "exception",
                        "data": {
                            "values": [
                                {
                                    "type": "TypeError",
                                    "stacktrace": {
                                        "frames": [
                                            {
                                                "filename": "app/orders.py",
                                                "function": "create_order",
                                                "lineno": 42,
                                                "in_app": True,
                                                "context_line": (
                                                    "promo_code = request.promo['code']"
                                                ),
                                            }
                                        ]
                                    },
                                }
                            ]
                        },
                    },
                    {"type": "breadcrumbs", "data": {"values": [{"message": "hit checkout"}]}},
                ]
            },
        )

    http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    tools = ObservabilityTools(
        phase3_settings(Path("/tmp")),
        fake_config(observability_api_url="https://sentry.io/api/0"),
        http_client=http,
    )
    snapshot = {
        "org_slug": "acme",
        "issue_id": "123456",
        "event_id": "abc123",
        "api_base": "https://sentry.io/api/0",
        "frames": [
            {
                "filename": "app/orders.py",
                "function": "create_order",
                "lineno": 42,
                "context_line": "promo = request.promo['co{snip}",
            }
        ],
    }
    try:
        enriched = await tools.fetch_sentry_event(snapshot)
    finally:
        await tools.aclose()
        await http.aclose()

    assert enriched["frames"][0]["context_line"] == "promo_code = request.promo['code']"
    assert enriched["breadcrumbs"]


@pytest.mark.asyncio
async def test_sentry_enrichment_never_calls_the_bare_api_base() -> None:
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(str(request.url))
        return httpx.Response(200, json={})

    http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    tools = ObservabilityTools(
        phase3_settings(Path("/tmp")),
        fake_config(observability_api_url="https://sentry.io/api/0"),
        http_client=http,
    )
    try:
        # No organization or issue: the base URL alone is not a valid target.
        enriched = await tools.fetch_sentry_event(
            {"api_base": "https://sentry.io/api/0", "issue_id": "", "org_slug": ""}
        )
    finally:
        await tools.aclose()
        await http.aclose()

    assert calls == []
    assert enriched["api_base"] == "https://sentry.io/api/0"


@pytest.mark.asyncio
async def test_sentry_enrichment_url_names_the_event_never_the_base() -> None:
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(str(request.url))
        return httpx.Response(200, json={})

    http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    tools = ObservabilityTools(
        phase3_settings(Path("/tmp")),
        fake_config(observability_api_url="https://sentry.io/api/0"),
        http_client=http,
    )
    try:
        await tools.fetch_sentry_event(
            {
                "org_slug": "acme",
                "issue_id": "123456",
                "event_id": "abc123",
                "api_base": "https://sentry.io/api/0",
            }
        )
    finally:
        await tools.aclose()
        await http.aclose()

    assert calls == [
        "https://sentry.io/api/0/organizations/acme/issues/123456/events/abc123/"
        "?collapse=adjacentEvents"
    ]


@pytest.mark.asyncio
async def test_sentry_enrichment_uses_fresh_token_from_provider() -> None:
    captured: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(request.headers.get("authorization", ""))
        return httpx.Response(200, json={"event_id": "abc123"})

    http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    tools = ObservabilityTools(
        phase3_settings(Path("/tmp")),
        fake_config(
            observability_api_url="https://sentry.io/api/0",
            observability_token="stale-run-start-token",
        ),
        http_client=http,
        token_provider=lambda: _fresh("refreshed-token-9999"),
    )
    try:
        await tools.fetch_sentry_event(
            {
                "org_slug": "acme",
                "issue_id": "123456",
                "event_id": "abc123",
                "api_base": "https://sentry.io/api/0",
            }
        )
    finally:
        await tools.aclose()
        await http.aclose()

    assert captured == ["Bearer refreshed-token-9999"]


@pytest.mark.asyncio
async def test_sentry_enrichment_falls_back_when_provider_returns_none() -> None:
    captured: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(request.headers.get("authorization", ""))
        return httpx.Response(200, json={"event_id": "abc123"})

    http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    tools = ObservabilityTools(
        phase3_settings(Path("/tmp")),
        fake_config(
            observability_api_url="https://sentry.io/api/0",
            observability_token="stale-run-start-token",
        ),
        http_client=http,
        token_provider=lambda: _fresh(None),
    )
    try:
        await tools.fetch_sentry_event(
            {
                "org_slug": "acme",
                "issue_id": "123456",
                "event_id": "abc123",
                "api_base": "https://sentry.io/api/0",
            }
        )
    finally:
        await tools.aclose()
        await http.aclose()

    assert captured == ["Bearer stale-run-start-token"]


async def _fresh(token: str | None) -> str | None:
    return token
