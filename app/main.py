"""FastAPI entrypoint for Ops Incident Copilot."""

import asyncio
import logging
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles

from app import api
from app.agents.brain import create_brain
from app.config import settings
from app.db import create_pool
from app.migrate import migrate
from app.runs import Conflict, NotFound, run_service

logging.basicConfig(level=settings.log_level)
logger = logging.getLogger("ops_copilot")


@asynccontextmanager
async def lifespan(app: FastAPI):
    brain = create_brain(settings.llm_model)
    await asyncio.to_thread(migrate, settings.database_url)
    async with (
        create_pool() as pool,
        run_service(settings.database_url, pool, brain) as service,
    ):
        app.state.pool = pool
        app.state.runs = service
        recovered = await service.recover()
        logger.info("ready: agents use %s, recovered %d runs", brain.name, recovered)
        yield


app = FastAPI(title="Ops Incident Copilot", version="0.1.2", lifespan=lifespan)
app.include_router(api.router)


@app.exception_handler(NotFound)
async def not_found(request: Request, exc: NotFound) -> JSONResponse:
    return JSONResponse({"detail": str(exc)}, status_code=404)


@app.exception_handler(Conflict)
async def conflict(request: Request, exc: Conflict) -> JSONResponse:
    return JSONResponse({"detail": str(exc)}, status_code=409)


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


# The web page. Mounted last, so it only gets paths that no endpoint above has claimed.
app.mount("/", StaticFiles(directory=Path(__file__).parent / "static", html=True))
