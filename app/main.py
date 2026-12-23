"""FastAPI entrypoint for Ops Incident Copilot."""

import asyncio
import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException, Request

from app.config import settings
from app.db import create_pool
from app.migrate import migrate

logging.basicConfig(level=settings.log_level)
logger = logging.getLogger("ops_copilot")


@asynccontextmanager
async def lifespan(app: FastAPI):
    await asyncio.to_thread(migrate, settings.database_url)
    pool = create_pool()
    await pool.open()
    app.state.pool = pool
    logger.info("database pool opened")
    try:
        yield
    finally:
        await pool.close()


app = FastAPI(title="Ops Incident Copilot", version="0.1.0", lifespan=lifespan)


@app.get("/health")
async def health() -> dict:
    """Liveness: the API process is up (does not touch the database)."""
    return {"status": "ok"}


@app.get("/health/db")
async def health_db(request: Request) -> dict:
    """Readiness: the database is reachable and pgvector is installed."""
    try:
        async with request.app.state.pool.connection(timeout=5) as conn:
            cur = await conn.execute("SELECT extversion FROM pg_extension WHERE extname = 'vector'")
            row = await cur.fetchone()
    except Exception as exc:
        logger.exception("database health check failed")
        raise HTTPException(status_code=503, detail="database unavailable") from exc
    return {"status": "ok", "pgvector": row[0] if row else None}
