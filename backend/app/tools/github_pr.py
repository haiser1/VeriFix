"""Minimal GitHub REST client for audit-friendly Draft/Ready PR creation.

Safety policy (AGENTS.md):
- head branches must match ``fix/sre-copilot-*`` and never be ``main``/``master``
- Open as Draft when confidence < threshold, or when auth/migration files change
- All network calls use exponential-backoff retries for transient failures
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any
from urllib.parse import quote, urlsplit

import httpx
from tenacity import (
    retry,
    retry_if_exception_type,
    stop_after_attempt,
    wait_exponential,
)

from app.config import Settings
from app.core.config_resolver import ResolvedProjectConfig
from app.sandbox.diff_guard import touches_sensitive_files

_SAFE_HEAD_BRANCH = re.compile(r"^(?:fix/sre-copilot-|fix/verifix-)[A-Za-z0-9._-]{1,80}$")
_SAFE_SLUG_PART = re.compile(r"^[A-Za-z0-9_.-]+$")
_RETRYABLE_STATUS = frozenset({429, 500, 502, 503, 504})
CONFIDENCE_POLICY_NOTE = (
    "Confidence is a deterministic heuristic policy signal (base score, verified "
    "reproduction, attempt penalty, and sensitive-file penalty), not a calibrated "
    "probability. Human approval remains authoritative for every pull request."
)


class GitHubError(RuntimeError):
    def __init__(self, message: str, status_code: int | None = None) -> None:
        super().__init__(message)
        self.status_code = status_code


class GitHubAuthError(GitHubError):
    pass


class _TransientGitHubError(Exception):
    pass


@dataclass(frozen=True)
class IncidentPRContext:
    incident_id: str
    fingerprint: str
    exception_type: str
    error_summary: str
    root_cause_hypothesis: str
    repro_verified: bool
    repro_summary: str
    patch_summary: str
    files_changed: Sequence[str]
    attempts: int
    confidence_score: float
    verification_summary: str
    tests_passed: bool
    tests_verified: bool = False
    pre_existing_failures: int = 0
    pre_existing_env_errors: int = 0
    new_regressions: int = 0
    trace_id: str | None = None


@dataclass(frozen=True)
class PullRequestResult:
    number: int
    url: str
    draft: bool
    head_branch: str
    base_branch: str
    # Only the local preview fills these; the GitHub response does not echo them.
    title: str = ""
    body: str = ""


def parse_repo_slug(repo_url: str) -> tuple[str, str]:
    """Return (owner, repo) for a slug or github.com HTTPS/SSH/scp URL."""
    if "://" not in repo_url and not repo_url.startswith("git@"):
        bare = repo_url.removesuffix(".git").strip("/")
        parts = bare.split("/")
        if len(parts) == 2 and all(_SAFE_SLUG_PART.fullmatch(part) for part in parts):
            return parts[0], parts[1]
        raise GitHubError(f"Invalid GitHub repository slug: {bare}")

    if repo_url.startswith("git@"):
        host_and_path = repo_url[4:]
        if ":" not in host_and_path:
            raise GitHubError(f"Invalid repository URL: {repo_url}")
        host, path = host_and_path.split(":", 1)
        if host.lower() != "github.com":
            raise GitHubError(f"Not a GitHub repository: {repo_url}")
        slug = path
    else:
        parsed = urlsplit(repo_url)
        host = (parsed.hostname or "").lower()
        if host != "github.com" or parsed.scheme not in {"https", "ssh"}:
            raise GitHubError(f"Not a GitHub repository: {repo_url}")
        slug = parsed.path.lstrip("/")

    slug = slug.removesuffix(".git").strip("/")
    parts = slug.split("/")
    if len(parts) != 2 or not all(_SAFE_SLUG_PART.fullmatch(part) for part in parts):
        raise GitHubError(f"Invalid GitHub repository slug: {slug}")
    return parts[0], parts[1]


def should_open_as_draft(
    confidence_score: float,
    files_changed: Sequence[str],
    threshold: float = 0.85,
) -> bool:
    return confidence_score < threshold or touches_sensitive_files(files_changed)


def incident_pr_title(context: IncidentPRContext) -> str:
    """The deterministic PR title for one incident."""
    return f"fix: {context.exception_type} in incident {context.incident_id[:8]}"


def build_pr_body(
    context: IncidentPRContext,
    draft_reasons: Sequence[str] = (),
) -> str:
    files = "\n".join(f"- `{_inline(filename)}`" for filename in context.files_changed)
    draft_section = ""
    if draft_reasons:
        reasons = "\n".join(f"- {_text(reason, 300)}" for reason in draft_reasons)
        draft_section = f"\n### Draft reasons\n\n{reasons}\n"

    return (
        "## VeriFix automated incident fix\n\n"
        "| Field | Value |\n"
        "| --- | --- |\n"
        f"| Incident | `{_inline(context.incident_id)}` |\n"
        f"| Fingerprint | `{_inline(context.fingerprint)}` |\n"
        f"| Exception | `{_inline(context.exception_type)}`: "
        f"{_text(context.error_summary, 200)} |\n"
        f"| Repro verified | {'yes' if context.repro_verified else 'no'} |\n"
        f"| Tests passed | {'yes' if context.tests_passed else 'no'} |\n"
        f"| Suite verified | {'yes' if context.tests_verified else 'no'} |\n"
        f"| New regressions | {context.new_regressions} |\n"
        f"| Pre-existing failures | {context.pre_existing_failures} |\n"
        f"| Pre-existing environment errors | {context.pre_existing_env_errors} |\n"
        f"| Attempts | {context.attempts} |\n"
        f"| Confidence | {context.confidence_score:.2f} |\n"
        f"| Trace ID | `{_inline(context.trace_id or 'unavailable')}` |\n\n"
        "### Root cause hypothesis\n\n"
        f"{_text(context.root_cause_hypothesis, 3000)}\n\n"
        "### Reproduction\n\n"
        f"{_text(context.repro_summary, 2000)}\n\n"
        "### Patch summary\n\n"
        f"{_text(context.patch_summary, 3000)}\n\n"
        "### Files changed\n\n"
        f"{files}\n\n"
        "### Verification\n\n"
        f"{_text(context.verification_summary, 2000)}\n\n"
        "### Confidence policy\n\n"
        f"{CONFIDENCE_POLICY_NOTE}\n"
        f"{draft_section}\n"
        "---\n"
        "Generated by VeriFix. Human review is required before merging.\n"
    )


def build_local_pr_preview(
    context: IncidentPRContext,
    settings: Settings,
    config: ResolvedProjectConfig,
    *,
    head_branch: str,
    base_branch: str | None = None,
) -> PullRequestResult:
    """Build the local preview of the PR a demo workspace would have opened.

    It reuses the real title/body/draft policy so the preview matches what the
    GitHub path produces, but it performs no network call. ``url`` is empty and
    ``number`` is ``0`` because no pull request exists on GitHub.
    """
    is_draft, reasons = incident_draft_decision(
        context,
        settings,
        threshold=config.confidence_threshold,
    )
    return PullRequestResult(
        number=0,
        url="",
        draft=is_draft,
        head_branch=head_branch,
        base_branch=base_branch or config.default_branch or settings.github_pr_base_branch,
        title=incident_pr_title(context),
        body=build_pr_body(context, reasons),
    )


class GitHubPRClient:
    def __init__(
        self,
        settings: Settings,
        config: ResolvedProjectConfig,
        http_client: httpx.AsyncClient | None = None,
    ) -> None:
        self._settings = settings
        self._config = config
        self._token = config.vcs.token or ""
        self._headers = {
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "VeriFix-Copilot",
        }
        if self._token:
            self._headers["Authorization"] = f"Bearer {self._token}"
        self._owns_client = http_client is None
        api_url = (config.vcs.api_url or settings.github_api_url).rstrip("/")
        self._client = http_client or httpx.AsyncClient(
            base_url=api_url,
            timeout=httpx.Timeout(30.0),
        )

    async def aclose(self) -> None:
        if self._owns_client:
            await self._client.aclose()

    async def create_incident_pr(
        self,
        repo_url: str | None,
        head_branch: str,
        context: IncidentPRContext,
        base_branch: str | None = None,
        draft: bool | None = None,
    ) -> PullRequestResult:
        is_draft, reasons = incident_draft_decision(
            context,
            self._settings,
            threshold=self._config.confidence_threshold,
        )
        title = incident_pr_title(context)
        body = build_pr_body(context, reasons)
        existing = await self.find_open_pull_request(repo_url, head_branch)
        if existing is not None:
            return await self.update_pull_request(
                existing,
                repo_url=repo_url,
                title=title,
                body=body,
            )
        return await self.create_pull_request(
            repo_url=repo_url,
            head_branch=head_branch,
            base_branch=base_branch,
            title=title,
            body=body,
            draft=is_draft if draft is None else draft,
        )

    async def find_open_pull_request(
        self,
        repo_url: str | None,
        head_branch: str,
    ) -> PullRequestResult | None:
        """Return an existing open PR for the deterministic incident branch."""
        if not self._token:
            return None
        resolved_repo_url = repo_url or self._config.repo_url
        if not resolved_repo_url:
            return None
        owner, repo = parse_repo_slug(resolved_repo_url)
        head = quote(f"{owner}:{head_branch}", safe="")
        try:
            response = await self._send(
                "GET",
                f"/repos/{owner}/{repo}/pulls?state=open&head={head}",
                None,
            )
        except _TransientGitHubError as exc:
            raise GitHubError(f"GitHub API unavailable while checking existing PRs: {exc}") from exc
        data = response.json()
        if not isinstance(data, list):
            return None
        for item in data:
            if not isinstance(item, dict):
                continue
            try:
                return PullRequestResult(
                    number=int(item["number"]),
                    url=str(item["html_url"]),
                    draft=bool(item.get("draft", False)),
                    head_branch=head_branch,
                    base_branch=str(item.get("base", {}).get("ref") or self._config.default_branch),
                )
            except (KeyError, TypeError, ValueError):
                continue
        return None

    async def update_pull_request(
        self,
        existing: PullRequestResult,
        *,
        repo_url: str | None,
        title: str,
        body: str,
    ) -> PullRequestResult:
        if not title.strip() or not body.strip():
            return existing
        resolved_repo_url = repo_url or self._config.repo_url
        if not resolved_repo_url:
            return existing
        owner, repo = parse_repo_slug(resolved_repo_url)
        try:
            response = await self._send(
                "PATCH",
                f"/repos/{owner}/{repo}/pulls/{existing.number}",
                {"title": title, "body": body},
            )
            data = response.json()
            if not isinstance(data, dict):
                return existing
            return PullRequestResult(
                number=int(data.get("number", existing.number)),
                url=str(data.get("html_url", existing.url)),
                draft=bool(data.get("draft", existing.draft)),
                head_branch=existing.head_branch,
                base_branch=existing.base_branch,
            )
        except GitHubError:
            return existing

    async def create_pull_request(
        self,
        repo_url: str | None,
        head_branch: str,
        base_branch: str | None,
        title: str,
        body: str,
        draft: bool,
    ) -> PullRequestResult:
        if not self._token:
            raise GitHubAuthError("GITHUB_TOKEN is required to open pull requests")
        allowed_prefix = self._config.branch_prefix
        is_allowed_custom = bool(
            allowed_prefix
            and head_branch.startswith(allowed_prefix)
            and head_branch not in {"main", "master"}
        )
        if not _SAFE_HEAD_BRANCH.fullmatch(head_branch) and not is_allowed_custom:
            raise GitHubError(
                "Refusing to open a PR from a non fix/verifix-* or fix/sre-copilot-* branch"
            )
        resolved_repo_url = repo_url or self._config.repo_url
        if not resolved_repo_url:
            raise GitHubError("No repository configured for pull request")
        resolved_base_branch = (
            base_branch or self._config.default_branch or self._settings.github_pr_base_branch
        )
        if not resolved_base_branch.strip() or resolved_base_branch == head_branch:
            raise GitHubError("Invalid base branch")
        if not title.strip() or len(title) > 250:
            raise GitHubError("PR title is empty or too long")
        if not body.strip():
            raise GitHubError("PR body is empty")

        owner, repo = parse_repo_slug(resolved_repo_url)
        payload: dict[str, Any] = {
            "title": title,
            "head": head_branch,
            "base": resolved_base_branch,
            "body": body,
            "draft": draft,
        }
        try:
            response = await self._send("POST", f"/repos/{owner}/{repo}/pulls", payload)
        except _TransientGitHubError as exc:
            raise GitHubError(f"GitHub API unavailable after retries: {exc}") from exc

        data = response.json()
        try:
            number = int(data["number"])
            html_url = str(data["html_url"])
        except (KeyError, TypeError, ValueError) as exc:
            raise GitHubError("GitHub returned an unexpected PR response") from exc
        return PullRequestResult(
            number=number,
            url=html_url,
            draft=bool(data.get("draft", draft)),
            head_branch=head_branch,
            base_branch=resolved_base_branch,
        )

    async def close_pull_request(
        self,
        repo_url: str | None,
        pull_request: str | int,
    ) -> bool:
        """Close a VeriFix pull request after a human rejection.

        The PR URL returned by GitHub is accepted as well as a number. This does
        not merge anything; it only records that the proposal was rejected.
        """
        if not self._token:
            raise GitHubAuthError("GITHUB_TOKEN is required to close pull requests")
        resolved_repo_url = repo_url or self._config.repo_url
        if not resolved_repo_url:
            raise GitHubError("No repository configured for pull request")
        number = parse_pull_request_number(pull_request)
        owner, repo = parse_repo_slug(resolved_repo_url)
        await self._send(
            "PATCH",
            f"/repos/{owner}/{repo}/pulls/{number}",
            {"state": "closed"},
        )
        return True

    @retry(
        retry=retry_if_exception_type(_TransientGitHubError),
        wait=wait_exponential(multiplier=0.2, min=0.2, max=2.0),
        stop=stop_after_attempt(3),
        reraise=True,
    )
    async def _send(
        self,
        method: str,
        path: str,
        payload: dict[str, Any] | None,
    ) -> httpx.Response:
        try:
            response = await self._client.request(
                method,
                path,
                json=payload,
                headers=self._headers,
            )
        except httpx.HTTPError as exc:
            raise _TransientGitHubError(str(exc)) from exc

        if response.status_code in _RETRYABLE_STATUS:
            raise _TransientGitHubError(f"HTTP {response.status_code}")
        if response.status_code >= 400:
            raise GitHubError(
                f"GitHub API {response.status_code}: {response.text[:500]}",
                status_code=response.status_code,
            )
        return response


def parse_pull_request_number(pull_request: str | int) -> int:
    if isinstance(pull_request, int):
        number = pull_request
    else:
        raw = pull_request.strip()
        if raw.isdigit():
            number = int(raw)
        else:
            parsed = urlsplit(raw)
            if (parsed.hostname or "").lower() != "github.com":
                raise GitHubError(f"Not a GitHub pull request URL: {raw}")
            parts = [part for part in parsed.path.split("/") if part]
            if len(parts) < 4 or parts[2] != "pull" or not parts[3].isdigit():
                raise GitHubError(f"Not a GitHub pull request URL: {raw}")
            number = int(parts[3])
    if number <= 0:
        raise GitHubError("Pull request number must be positive")
    return number


def incident_draft_decision(
    context: IncidentPRContext,
    settings: Settings,
    threshold: float | None = None,
) -> tuple[bool, tuple[str, ...]]:
    effective_threshold = threshold if threshold is not None else settings.pr_confidence_threshold
    reasons: list[str] = []
    if context.confidence_score < effective_threshold:
        reasons.append(
            f"Confidence {context.confidence_score:.2f} is below {effective_threshold:.2f}"
        )
    if touches_sensitive_files(context.files_changed):
        reasons.append("Auth or migration files are touched")
    return bool(reasons), tuple(reasons)


def _text(value: str, limit: int) -> str:
    return " ".join(value.split())[:limit] if value else "n/a"


def _inline(value: str) -> str:
    return value.replace("`", "'").replace("\n", " ")[:250]
