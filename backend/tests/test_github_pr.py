from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any

import httpx
import pytest

from app.config import Settings
from app.core.config_resolver import ResolvedProjectConfig
from app.tools.github_pr import (
    GitHubAuthError,
    GitHubError,
    GitHubPRClient,
    IncidentPRContext,
    build_pr_body,
    incident_draft_decision,
    parse_repo_slug,
    should_open_as_draft,
)

REPO_URL = "https://github.com/owner/repo.git"


def _context(
    confidence: float = 0.92,
    files: list[str] | None = None,
) -> IncidentPRContext:
    return IncidentPRContext(
        incident_id="incident-abc12345",
        fingerprint="deadbeef",
        exception_type="TypeError",
        error_summary="'NoneType' object is not subscriptable",
        root_cause_hypothesis="Promo code is omitted and defaults to None.",
        repro_verified=True,
        repro_summary="Reproduced with an order lacking promo.",
        patch_summary="Default missing promo code to an empty mapping.",
        files_changed=files or ["app/billing.py"],
        attempts=2,
        confidence_score=confidence,
        verification_summary="Sandbox tests pass.",
        tests_passed=True,
        trace_id="4bf92f3577b34da6a3ce929d0e0e4736",
    )


def _client(
    settings: Settings,
    handler: Callable[[httpx.Request], httpx.Response],
) -> tuple[GitHubPRClient, httpx.AsyncClient]:
    http = httpx.AsyncClient(
        transport=httpx.MockTransport(handler),
        base_url=settings.github_api_url,
    )
    config = ResolvedProjectConfig(
        repo_url="owner/repo",
        default_branch=settings.github_pr_base_branch,
        github_token=(
            settings.github_token.get_secret_value() if settings.github_token is not None else None
        ),
        observability_provider=settings.observability_provider,
    )
    return GitHubPRClient(settings, config, http_client=http), http


@pytest.mark.asyncio
async def test_creates_pull_request_with_token() -> None:
    captured: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["method"] = request.method
        captured["path"] = request.url.path
        captured["authorization"] = request.headers.get("Authorization")
        captured["payload"] = json.loads(request.content)
        return httpx.Response(
            201,
            json={
                "number": 7,
                "html_url": "https://github.com/owner/repo/pull/7",
                "draft": True,
            },
        )

    settings = Settings(github_token="test-token")
    client, http = _client(settings, handler)
    try:
        result = await client.create_pull_request(
            repo_url=REPO_URL,
            head_branch="fix/sre-copilot-abc12345",
            base_branch="main",
            title="fix: TypeError in incident incident-",
            body="Audit body",
            draft=True,
        )
    finally:
        await http.aclose()

    assert captured["method"] == "POST"
    assert captured["path"] == "/repos/owner/repo/pulls"
    assert captured["authorization"] == "Bearer test-token"
    assert captured["payload"]["head"] == "fix/sre-copilot-abc12345"
    assert captured["payload"]["base"] == "main"
    assert captured["payload"]["draft"] is True
    assert result.number == 7
    assert result.draft is True
    assert result.url == "https://github.com/owner/repo/pull/7"


@pytest.mark.asyncio
async def test_missing_token_fails_before_network() -> None:
    called = False

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal called
        called = True
        return httpx.Response(201, json={})

    settings = Settings(github_token=None)
    client, http = _client(settings, handler)
    try:
        with pytest.raises(GitHubAuthError, match="GITHUB_TOKEN"):
            await client.create_pull_request(
                REPO_URL, "fix/sre-copilot-abc", "main", "title", "body", draft=True
            )
    finally:
        await http.aclose()
    assert called is False


@pytest.mark.asyncio
async def test_rejects_unsafe_branches() -> None:
    called = False

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal called
        called = True
        return httpx.Response(201, json={"number": 1, "html_url": "x"})

    settings = Settings(github_token="test-token")
    client, http = _client(settings, handler)
    try:
        with pytest.raises(GitHubError, match="non fix"):
            await client.create_pull_request(REPO_URL, "main", "main", "title", "body", draft=True)
        with pytest.raises(GitHubError, match="Invalid base"):
            await client.create_pull_request(
                REPO_URL,
                "fix/sre-copilot-abc",
                "fix/sre-copilot-abc",
                "title",
                "body",
                draft=True,
            )
    finally:
        await http.aclose()
    assert called is False


@pytest.mark.asyncio
async def test_surfaces_auth_error_status() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(401, json={"message": "Bad credentials"})

    settings = Settings(github_token="bad-token")
    client, http = _client(settings, handler)
    try:
        with pytest.raises(GitHubError) as exc_info:
            await client.create_pull_request(
                REPO_URL,
                "fix/sre-copilot-abc",
                "main",
                "title",
                "body",
                draft=True,
            )
    finally:
        await http.aclose()
    assert exc_info.value.status_code == 401


@pytest.mark.asyncio
async def test_retries_transient_failures() -> None:
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if calls == 1:
            return httpx.Response(500, json={"message": "boom"})
        return httpx.Response(
            201,
            json={"number": 9, "html_url": "https://github.com/owner/repo/pull/9"},
        )

    settings = Settings(github_token="test-token")
    client, http = _client(settings, handler)
    try:
        result = await client.create_pull_request(
            REPO_URL,
            "fix/sre-copilot-abc",
            "main",
            "title",
            "body",
            draft=False,
        )
    finally:
        await http.aclose()

    assert calls == 2
    assert result.number == 9


def test_draft_policy() -> None:
    settings = Settings(pr_confidence_threshold=0.85)
    low, low_reasons = incident_draft_decision(_context(confidence=0.4), settings)
    assert low is True
    assert any("Confidence" in reason for reason in low_reasons)

    high, high_reasons = incident_draft_decision(_context(confidence=0.95), settings)
    assert high is False
    assert high_reasons == ()

    sensitive, sensitive_reasons = incident_draft_decision(
        _context(confidence=0.99, files=["app/auth/service.py"]),
        settings,
    )
    assert sensitive is True
    assert any("Auth" in reason for reason in sensitive_reasons)

    assert should_open_as_draft(0.9, ["app/billing.py"]) is False
    assert should_open_as_draft(0.5, ["app/billing.py"]) is True
    assert should_open_as_draft(0.99, ["migrations/0001_init.py"]) is True


def test_build_pr_body_contains_audit_context() -> None:
    body = build_pr_body(_context(), draft_reasons=("Confidence too low",))

    assert "VeriFix automated incident fix" in body
    assert "incident-abc12345" in body
    assert "Promo code is omitted" in body
    assert "app/billing.py" in body
    assert "Draft reasons" in body
    assert "heuristic policy signal" in body
    assert "not a calibrated probability" in body
    assert "Human review is required" in body


def test_build_pr_body_reports_pre_existing_failures_honestly() -> None:
    context = IncidentPRContext(
        **{
            **_context().__dict__,
            "tests_passed": True,
            "tests_verified": False,
            "pre_existing_failures": 2,
            "pre_existing_env_errors": 21,
            "new_regressions": 0,
            "verification_summary": "21 pre-existing environment errors remain unchanged.",
        }
    )

    body = build_pr_body(context)

    assert "| Tests passed | yes |" in body
    assert "| Suite verified | no |" in body
    assert "| New regressions | 0 |" in body
    assert "| Pre-existing failures | 2 |" in body
    assert "| Pre-existing environment errors | 21 |" in body


@pytest.mark.asyncio
async def test_create_incident_pr_uses_draft_policy() -> None:
    payloads: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "GET":
            return httpx.Response(200, json=[])
        payloads.append(json.loads(request.content))
        return httpx.Response(
            201,
            json={"number": 11, "html_url": "https://github.com/owner/repo/pull/11"},
        )

    settings = Settings(github_token="test-token", pr_confidence_threshold=0.85)
    client, http = _client(settings, handler)
    try:
        result = await client.create_incident_pr(
            REPO_URL,
            "fix/sre-copilot-incident",
            _context(confidence=0.4),
        )
    finally:
        await http.aclose()

    assert payloads[0]["draft"] is True
    assert payloads[0]["base"] == "main"
    assert result.head_branch == "fix/sre-copilot-incident"


@pytest.mark.asyncio
async def test_create_incident_pr_reuses_existing_open_pr() -> None:
    methods: list[str] = []
    updated: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        methods.append(request.method)
        if request.method == "GET":
            assert request.url.path == "/repos/owner/repo/pulls"
            assert request.url.params["head"] == "owner:fix/sre-copilot-incident"
            return httpx.Response(
                200,
                json=[
                    {
                        "number": 9,
                        "html_url": "https://github.com/owner/repo/pull/9",
                        "draft": False,
                        "head": {"ref": "fix/sre-copilot-incident"},
                        "base": {"ref": "main"},
                    }
                ],
            )
        assert request.method == "PATCH"
        updated.update(json.loads(request.content))
        return httpx.Response(
            200,
            json={
                "number": 9,
                "html_url": "https://github.com/owner/repo/pull/9",
                "draft": False,
            },
        )

    settings = Settings(github_token="test-token", pr_confidence_threshold=0.85)
    client, http = _client(settings, handler)
    try:
        result = await client.create_incident_pr(
            REPO_URL,
            "fix/sre-copilot-incident",
            _context(confidence=0.4),
        )
    finally:
        await http.aclose()

    assert methods == ["GET", "PATCH"]
    assert result.number == 9
    assert result.head_branch == "fix/sre-copilot-incident"
    assert "incident-abc12345" in updated["body"]


def test_parse_repo_slug() -> None:
    assert parse_repo_slug(REPO_URL) == ("owner", "repo")
    assert parse_repo_slug("git@github.com:owner/repo.git") == ("owner", "repo")
    assert parse_repo_slug("ssh://git@github.com/owner/repo") == ("owner", "repo")

    with pytest.raises(GitHubError, match="Not a GitHub"):
        parse_repo_slug("https://gitlab.com/owner/repo.git")
    with pytest.raises(GitHubError, match="Invalid GitHub repository slug"):
        parse_repo_slug("https://github.com/owner")


@pytest.mark.asyncio
async def test_closes_pull_request_by_url() -> None:
    captured: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["method"] = request.method
        captured["path"] = request.url.path
        captured["payload"] = json.loads(request.content)
        return httpx.Response(200, json={"state": "closed"})

    settings = Settings(github_token="test-token")
    client, http = _client(settings, handler)
    try:
        closed = await client.close_pull_request(REPO_URL, "https://github.com/owner/repo/pull/7")
    finally:
        await http.aclose()

    assert closed is True
    assert captured["method"] == "PATCH"
    assert captured["path"] == "/repos/owner/repo/pulls/7"
    assert captured["payload"] == {"state": "closed"}


@pytest.mark.asyncio
async def test_close_requires_token() -> None:
    called = False

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal called
        called = True
        return httpx.Response(200, json={})

    settings = Settings(github_token=None)
    client, http = _client(settings, handler)
    try:
        with pytest.raises(GitHubAuthError, match="GITHUB_TOKEN"):
            await client.close_pull_request(REPO_URL, 7)
    finally:
        await http.aclose()
    assert called is False


def test_parse_pull_request_number() -> None:
    from app.tools.github_pr import parse_pull_request_number

    assert parse_pull_request_number(7) == 7
    assert parse_pull_request_number("7") == 7
    assert parse_pull_request_number("https://github.com/owner/repo/pull/42") == 42
    with pytest.raises(GitHubError):
        parse_pull_request_number("https://example.com/owner/repo/pull/42")
    with pytest.raises(GitHubError):
        parse_pull_request_number("https://github.com/owner/repo/issues/42")
