from dataclasses import dataclass
from functools import lru_cache

from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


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

    database_url: str = "postgresql+asyncpg://verifix:verifix@localhost:55432/verifix"
    redis_url: str = "redis://localhost:6379/0"
    dedup_ttl_seconds: int = 900
    create_tables_on_startup: bool = True
    enable_demo_endpoints: bool = False

    default_repo_url: str = ""
    default_base_commit: str = "HEAD"

    cors_origins: str = "http://localhost:3000"
    webhook_api_key: str | None = None
    max_payload_bytes: int = 1_000_000

    sandbox_image: str = "verifix-sandbox:latest"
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
    llm_timeout_seconds: int = 60
    llm_max_output_tokens: int = 4096
    agent_max_tool_chars: int = 12_000
    notification_provider: str = "slack"
    notification_webhook_url: SecretStr | None = None

    @property
    def cors_origin_list(self) -> list[str]:
        return [origin.strip() for origin in self.cors_origins.split(",") if origin.strip()]

    @property
    def allowed_git_host_list(self) -> list[str]:
        return [host.strip().lower() for host in self.allowed_git_hosts.split(",") if host.strip()]


@dataclass(frozen=True)
class LLMRuntime:
    """Non-credential LLM transport limits kept out of agent/tool code."""

    api_base: str = ""
    timeout_seconds: int = 60
    max_output_tokens: int = 4096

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
