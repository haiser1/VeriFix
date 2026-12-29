import re
from dataclasses import dataclass
from functools import lru_cache
from typing import Literal

from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

# Only a real GitHub pull request URL is accepted for the demo showcase link.
_DEMO_SHOWCASE_PR_RE = re.compile(
    r"^https://github\.com/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+/pull/[0-9]+$"
)


class Settings(BaseSettings):
    """Typed application settings, loaded from environment / .env."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    app_name: str = "VeriFix"
    app_env: str = "development"
    log_level: str = "INFO"
    log_json: bool = True
    # Sentry reporting for this backend (errors, traces, logs). Disabled when empty.
    sentry_dsn: str = ""
    sentry_traces_sample_rate: float = 0.1

    database_url: str = "postgresql+asyncpg://verifix:verifix@localhost:55432/verifix"
    redis_url: str = "redis://localhost:6379/0"
    # Recycle pooled connections before the provider drops them. Neon PgBouncer
    # closes idle server-side connections, so a short recycle keeps the pool
    # from handing out a dead connection.
    db_pool_recycle_seconds: int = 300
    # 5 + 10 = 15 pooled app connections stay available for HTTP requests and
    # short worker DB blocks; the checkpointer owns a separate 4-connection pool.
    db_pool_size: int = 5
    db_max_overflow: int = 10
    # The LangGraph checkpointer keeps its own psycopg pool so it does not hold a
    # single connection for the whole process lifetime.
    checkpointer_pool_min_size: int = 1
    checkpointer_pool_max_size: int = 4
    checkpointer_pool_max_lifetime_seconds: int = 300
    # Remediation queue: Redis Streams consumer group on a dedicated Redis
    # client so a blocking XREADGROUP cannot starve request-path commands.
    queue_consumer_group: str = "verifix-workers"
    queue_consumer_name: str = ""
    # Each concurrent remediation may run a 512m sandbox container, so the
    # default stays at two run per backend process.
    queue_max_concurrent: int = 2
    # A blocking read costs one Redis command per block, and hosted Redis bills
    # per command, so the block is long. It must stay under the worker client's
    # 30s socket timeout.
    queue_block_ms: int = 20_000
    # An entry idle for less than 20 minutes is still assumed to be running.
    queue_claim_min_idle_ms: int = 1_200_000
    # XAUTOCLAIM is throttled to one command every five minutes when idle.
    queue_claim_interval_seconds: float = 300.0
    queue_max_len: int = 10_000
    dedup_ttl_seconds: int = 900
    # Runs "alembic upgrade head" on startup so the schema is owned by the
    # revision chain in backend/migrations/versions.
    run_migrations_on_startup: bool = True
    enable_demo_endpoints: bool = False
    # Outbound notification integrations (Slack/Discord/email/custom webhooks)
    # are hidden until the skeleton is finished and tested.
    enable_notification_integrations: bool = False
    # Demo workspace dry-run policy: a demo workspace previews the pull request
    # locally unless this is turned on, in which case a real PR is opened
    # against the demo target repository.
    demo_open_real_pr: bool = False
    # Optional link to a real, previously recorded VeriFix pull request, shown
    # next to simulated previews so reviewers can see a real PR.
    demo_showcase_pr_url: str | None = None

    default_repo_url: str = ""
    default_base_commit: str = "HEAD"

    cors_origins: str = "http://localhost:3000"
    webhook_api_key: str | None = None
    max_payload_bytes: int = 1_000_000

    # Multi-tenant session auth (GitHub OAuth2 -> HttpOnly JWT session cookie).
    jwt_secret_key: str = ""
    jwt_expire_minutes: int = 10_080
    frontend_url: str = "http://localhost:3000"
    # Public base URL of this API (used for OAuth redirect_uri). Empty means
    # "derive it from the incoming request".
    backend_public_url: str = ""
    # "lax" for same-site deployments, "none" when the frontend and the API
    # live on different sites (cross-site cookies require Secure).
    session_cookie_samesite: Literal["lax", "strict", "none"] = "lax"

    # GitHub App (1-click installation) and GitHub OAuth2 login.
    github_app_id: str = ""
    github_app_slug: str = ""
    github_client_id: str = ""
    github_client_secret: str = ""
    github_private_key: str = ""

    # Sentry Public Integration (1-click install).
    sentry_app_slug: str = ""
    sentry_client_id: str = ""
    sentry_client_secret: str = ""

    sandbox_timeout_seconds: int = 30
    sandbox_mem_limit: str = "512m"
    sandbox_nano_cpus: int = 1_000_000_000
    sandbox_pids_limit: int = 256
    sandbox_max_output_chars: int = 200_000

    diff_max_files: int = 5
    max_patch_bytes: int = 524_288

    workspace_root: str = "/tmp/verifix-workspaces"
    git_timeout_seconds: int = 60
    allowed_git_hosts: str = "github.com"
    allow_local_repos: bool = False
    git_author_name: str = "VeriFix Bot"
    git_author_email: str = "verifix-bot@users.noreply.github.com"

    github_token: SecretStr | None = None
    github_api_url: str = "https://api.github.com"
    github_pr_base_branch: str = "main"
    pr_confidence_threshold: float = 0.85

    verifix_encryption_key: str = ""
    observability_provider: str = "sentry"
    observability_api_url: str = ""
    observability_logs_url: str = ""
    observability_org_slug: str = ""
    observability_project_slug: str = ""
    observability_token: SecretStr | None = None
    llm_provider: str | None = None
    llm_model: str | None = None
    llm_fast_model: str | None = None
    llm_reasoning_model: str | None = None
    llm_api_key: SecretStr | None = None
    llm_api_base: str = ""
    llm_timeout_seconds: int = 180
    # Reasoning models bill reasoning tokens against max_tokens, so the budget
    # must cover reasoning plus the structured answer.
    llm_max_output_tokens: int = 16_384
    agent_max_tool_chars: int = 12_000
    notification_provider: str = "slack"
    notification_webhook_url: SecretStr | None = None

    @property
    def cors_origin_list(self) -> list[str]:
        return [origin.strip() for origin in self.cors_origins.split(",") if origin.strip()]

    @property
    def allowed_git_host_list(self) -> list[str]:
        return [host.strip().lower() for host in self.allowed_git_hosts.split(",") if host.strip()]

    @property
    def validated_demo_showcase_pr_url(self) -> str | None:
        """The showcase PR link, or ``None`` when it is empty or not a GitHub PR."""
        candidate = (self.demo_showcase_pr_url or "").strip()
        if not candidate or not _DEMO_SHOWCASE_PR_RE.fullmatch(candidate):
            return None
        return candidate


@dataclass(frozen=True)
class LLMRuntime:
    """Non-credential LLM transport limits kept out of agent/tool code."""

    api_base: str = ""
    timeout_seconds: int = 180
    max_output_tokens: int = 16_384

    @classmethod
    def from_settings(cls, settings: Settings) -> "LLMRuntime":
        return cls(
            api_base=settings.llm_api_base,
            timeout_seconds=settings.llm_timeout_seconds,
            max_output_tokens=settings.llm_max_output_tokens,
        )


@lru_cache
def get_settings() -> Settings:
    return Settings()
