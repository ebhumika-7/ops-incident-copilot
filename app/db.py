"""Postgres connection pool (psycopg 3, async)."""

from psycopg_pool import AsyncConnectionPool

from app.config import settings


def create_pool() -> AsyncConnectionPool:
    """Build the pool closed; the FastAPI lifespan opens and closes it."""
    return AsyncConnectionPool(
        conninfo=settings.database_url,
        min_size=1,
        max_size=5,
        open=False,
    )
