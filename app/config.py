"""Application settings, read from environment variables (and .env when run locally)."""

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    database_url: str = "postgresql://copilot:copilot@localhost:5432/copilot"
    log_level: str = "INFO"
    api_key: str = ""  # required by every endpoint except the health checks
    llm_model: str = ""  # "provider:model", or empty for the rule-based baseline

    embedding_model: str = "BAAI/bge-small-en-v1.5"
    embedding_cache_dir: str | None = None  # None: fastembed's default temporary directory


settings = Settings()
