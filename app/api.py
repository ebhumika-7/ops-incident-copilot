"""HTTP endpoints for incidents, diagnosis runs and approvals."""

import asyncio
import hmac
import json
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from typing import Annotated, Any, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Header, HTTPException, Request, Security
from fastapi.responses import StreamingResponse
from fastapi.security import APIKeyHeader
from psycopg.rows import dict_row
from pydantic import AwareDatetime, BaseModel, Field, model_validator

from app.config import settings
from app.runs import Decision, RunService
from app.tools.toolbox import MAX_RANGE

POLL_SECONDS = 0.5
CHART_POINTS = 200


def require_api_key(
    key: Annotated[str | None, Security(APIKeyHeader(name="X-API-Key", auto_error=False))],
) -> None:
    if not settings.api_key:
        raise HTTPException(503, "API_KEY is not configured on the server")
    if not hmac.compare_digest((key or "").encode(), settings.api_key.encode()):
        raise HTTPException(401, "missing or invalid X-API-Key header")


router = APIRouter(dependencies=[Depends(require_api_key)])


def get_service(request: Request) -> RunService:
    return request.app.state.runs


Service = Annotated[RunService, Depends(get_service)]


class IncidentIn(BaseModel):
    title: str = Field(min_length=1, max_length=200)
    description: str | None = Field(None, max_length=4000)
    severity: Literal["sev1", "sev2", "sev3"] = "sev3"
    window_start: AwareDatetime | None = Field(None, description="Default: 1 hour before the end.")
    window_end: AwareDatetime | None = Field(None, description="Default: now.")

    @model_validator(mode="after")
    def fill_window(self) -> "IncidentIn":
        self.window_end = self.window_end or datetime.now(UTC)
        self.window_start = self.window_start or self.window_end - timedelta(hours=1)
        if not timedelta(0) < self.window_end - self.window_start <= MAX_RANGE:
            raise ValueError("the window must be longer than zero and at most 24 hours")
        return self


class DecisionIn(BaseModel):
    decision: Decision
    decided_by: str = Field(min_length=1, max_length=100)
    comment: str | None = Field(None, max_length=2000)


async def _fetch(request: Request, sql: str, *params: Any) -> list[dict]:
    async with (
        request.app.state.pool.connection() as conn,
        conn.cursor(row_factory=dict_row) as cur,
    ):
        await cur.execute(sql, params)
        return await cur.fetchall()


async def _fetch_one(request: Request, what: str, sql: str, *params: Any) -> dict:
    rows = await _fetch(request, sql, *params)
    if not rows:
        raise HTTPException(404, f"{what} not found")
    return rows[0]


@router.post("/incidents", status_code=201)
async def create_incident(request: Request, incident: IncidentIn) -> dict:
    return await _fetch_one(
        request,
        "incident",
        "INSERT INTO incidents (title, description, severity, window_start, window_end) "
        "VALUES (%s, %s, %s, %s, %s) RETURNING *",
        incident.title,
        incident.description,
        incident.severity,
        incident.window_start,
        incident.window_end,
    )


@router.get("/incidents")
async def list_incidents(request: Request) -> list[dict]:
    """The newest incidents, each with the state of its latest run (null if never diagnosed)."""
    return await _fetch(
        request,
        "SELECT i.*, r.status AS run_status, r.decision FROM incidents i LEFT JOIN LATERAL ("
        "  SELECT r.status, a.decision FROM agent_runs r LEFT JOIN approvals a ON a.run_id = r.id"
        "  WHERE r.incident_id = i.id ORDER BY r.started_at DESC LIMIT 1"
        ") r ON true ORDER BY i.created_at DESC LIMIT 100",
    )


@router.get("/incidents/{incident_id}")
async def get_incident(request: Request, incident_id: UUID) -> dict:
    sql = "SELECT * FROM incidents WHERE id = %s"
    return await _fetch_one(request, "incident", sql, incident_id)


@router.get("/incidents/{incident_id}/signals")
async def get_signals(request: Request, incident_id: UUID) -> dict:
    """Metrics and deploys in the incident window, for charts: metrics[metric][service] = points."""
    incident = await get_incident(request, incident_id)
    start, end = incident["window_start"], incident["window_end"]
    metrics: dict[str, dict[str, list]] = {}
    if not (start and end):
        return {"start": start, "end": end, "metrics": metrics, "deployments": []}
    bucket = max(timedelta(minutes=1), (end - start) / CHART_POINTS)
    rows = await _fetch(
        request,
        "SELECT metric, service, date_bin(%s, ts, %s) AS at, round(avg(value)::numeric, 2)::float8 "
        "AS value FROM metrics WHERE ts >= %s AND ts <= %s GROUP BY 1, 2, 3 ORDER BY 1, 2, 3",
        *(bucket, start, start, end),
    )
    for row in rows:
        points = metrics.setdefault(row["metric"], {}).setdefault(row["service"], [])
        points.append([row["at"], row["value"]])
    deployments = await _fetch(
        request,
        "SELECT ts, service, version, summary FROM deployments WHERE ts >= %s AND ts <= %s "
        "ORDER BY ts LIMIT 100",
        *(start, end),
    )
    return {"start": start, "end": end, "metrics": metrics, "deployments": deployments}


@router.post("/incidents/{incident_id}/diagnose", status_code=202)
async def diagnose(incident_id: UUID, service: Service) -> dict:
    """Start a run in the background. Follow it at /runs/{run_id} or /runs/{run_id}/events."""
    return {"run_id": await service.start(incident_id)}


@router.get("/incidents/{incident_id}/trace")
async def get_trace(request: Request, incident_id: UUID) -> dict:
    """Every run of the incident, newest first, with every step it took."""
    await get_incident(request, incident_id)
    runs = await _fetch(
        request,
        "SELECT * FROM agent_runs WHERE incident_id = %s ORDER BY started_at DESC",
        incident_id,
    )
    for run in runs:
        sql = "SELECT * FROM agent_steps WHERE run_id = %s ORDER BY seq"
        run["steps"] = await _fetch(request, sql, run["id"])
    return {"incident_id": incident_id, "runs": runs}


@router.get("/runs/{run_id}")
async def get_run(request: Request, run_id: UUID) -> dict:
    return await _fetch_one(
        request,
        "run",
        "SELECT r.*, a.id AS approval_id, a.decision, a.decided_by, a.decided_at "
        "FROM agent_runs r LEFT JOIN approvals a ON a.run_id = r.id WHERE r.id = %s",
        run_id,
    )


@router.get("/runs/{run_id}/events")
async def stream_run(
    request: Request, run_id: UUID, last_event_id: Annotated[int, Header(ge=0)] = 0
) -> StreamingResponse:
    """Server-sent events: a `step` per agent step, then a `status` when the run stops working.

    Reconnecting with Last-Event-ID continues after that step.
    """
    await get_run(request, run_id)

    async def events() -> AsyncIterator[str]:
        seen = last_event_id
        while True:
            # Read the status before the steps, so no step can slip in after the last read.
            run = await get_run(request, run_id)
            sql = "SELECT * FROM agent_steps WHERE run_id = %s AND seq > %s ORDER BY seq"
            for step in await _fetch(request, sql, run_id, seen):
                seen = step["seq"]
                yield f"id: {seen}\nevent: step\ndata: {json.dumps(step, default=str)}\n\n"
            if run["status"] != "running":
                data = {key: run[key] for key in ("status", "approval_id", "error")}
                yield f"event: status\ndata: {json.dumps(data, default=str)}\n\n"
                return
            await asyncio.sleep(POLL_SECONDS)

    return StreamingResponse(events(), media_type="text/event-stream")


@router.get("/approvals")
async def list_pending_approvals(request: Request) -> list[dict]:
    """Plans waiting for a decision, oldest first."""
    return await _fetch(
        request,
        "SELECT a.*, r.incident_id FROM approvals a JOIN agent_runs r ON r.id = a.run_id "
        "WHERE a.decision IS NULL AND r.status = 'awaiting_approval' ORDER BY a.requested_at",
    )


@router.post("/approvals/{approval_id}")
async def decide(approval_id: UUID, body: DecisionIn, service: Service) -> dict:
    """Approve or reject a plan. Approved plans are executed as a dry run."""
    run_id = await service.decide(approval_id, body.decision, body.decided_by, body.comment)
    return {"run_id": run_id, "decision": body.decision}
