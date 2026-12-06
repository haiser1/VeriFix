from functools import lru_cache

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

    @property
    def cors_origin_list(self) -> list[str]:
        return [origin.strip() for origin in self.cors_origins.split(",") if origin.strip()]


@lru_cache
def get_settings() -> Settings:
    return Settings()
