"""Application settings, read from environment variables (and .env when run locally)."""

from dotenv import load_dotenv
from pydantic_settings import BaseSettings

load_dotenv()  # into os.environ, because the LLM libraries read their API keys from there


class Settings(BaseSettings):
    database_url: str = "postgresql://copilot:copilot@localhost:5432/copilot"
    log_level: str = "INFO"
    api_key: str = ""  # required by every endpoint except the health checks
    llm_model: str = ""  # "provider:model", or empty for the rule-based baseline
    llm_requests_per_minute: float | None = None  # slow down to fit a provider's rate limit

    embedding_model: str = "BAAI/bge-small-en-v1.5"
    embedding_cache_dir: str | None = None  # None: fastembed's default temporary directory


settings = Settings()
