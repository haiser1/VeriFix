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

    database_url: str = "postgresql+asyncpg://verifix:verifix@localhost:55432/verifix"
    redis_url: str = "redis://localhost:6379/0"
    dedup_ttl_seconds: int = 900
    create_tables_on_startup: bool = True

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
    observability_token: SecretStr | None = None
    llm_provider: str | None = None
    llm_model: str | None = None
    llm_api_key: SecretStr | None = None

    @property
    def cors_origin_list(self) -> list[str]:
        return [origin.strip() for origin in self.cors_origins.split(",") if origin.strip()]

    @property
    def allowed_git_host_list(self) -> list[str]:
        return [host.strip().lower() for host in self.allowed_git_hosts.split(",") if host.strip()]


@lru_cache
def get_settings() -> Settings:
    return Settings()
