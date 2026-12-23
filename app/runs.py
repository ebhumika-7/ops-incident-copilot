"""Run the agent graph for an incident, and keep every run durable and auditable.

A run's progress lives in Postgres: LangGraph checkpoints say where it stopped, `agent_steps`
says what it did, and `approvals` holds the human decision. After a restart, `recover` picks up
whatever was in progress. This assumes a single API process.
"""

import asyncio
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any, Literal
from uuid import UUID, uuid4

import psycopg
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from langgraph.types import Command
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from psycopg_pool import AsyncConnectionPool

from app.agents.brain import Brain
from app.agents.graph import State, build_graph
from app.agents.schemas import Incident
from app.agents.trace import RunContext
from app.tools.toolbox import ToolBox

logger = logging.getLogger("ops_copilot.runs")
Decision = Literal["approved", "rejected"]


class NotFound(Exception):
    pass


class Conflict(Exception):
    pass


class PostgresRecorder:
    """Writes one `agent_steps` row per step."""

    def __init__(self, pool: AsyncConnectionPool, run_id: str):
        self._pool = pool
        self._run_id = run_id

    async def record(
        self,
        agent: str,
        step_type: str,
        *,
        tool_name: str | None = None,
        input_data: Any = None,
        output_data: Any = None,
        latency_ms: int | None = None,
        error: str | None = None,
    ) -> None:
        async with self._pool.connection() as conn:
            # Agents run in parallel, so take turns when numbering the steps of a run.
            await conn.execute(
                "SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))", (self._run_id,)
            )
            await conn.execute(
                "INSERT INTO agent_steps (run_id, seq, agent, step_type, tool_name, input_data, "
                "output_data, latency_ms, error) "
                "SELECT %s, coalesce(max(seq), 0) + 1, %s, %s, %s, %s, %s, %s, %s "
                "FROM agent_steps WHERE run_id = %s",
                (
                    self._run_id,
                    agent,
                    step_type,
                    tool_name,
                    _jsonb(input_data),
                    _jsonb(output_data),
                    latency_ms,
                    error,
                    self._run_id,
                ),
            )


def _jsonb(value: Any) -> Jsonb | None:
    return None if value is None else Jsonb(value)


class PostgresGate:
    """The approval gate, backed by the `approvals` table."""

    def __init__(self, pool: AsyncConnectionPool):
        self._pool = pool

    async def request(self, run_id: str, plan: dict) -> None:
        """Safe to repeat: a plan is only submitted once per run."""
        async with self._pool.connection() as conn:
            cur = await conn.execute(
                "INSERT INTO approvals (run_id, proposed_plan) VALUES (%s, %s) "
                "ON CONFLICT (run_id) DO NOTHING",
                (run_id, Jsonb(plan)),
            )
            if cur.rowcount:
                await conn.execute(
                    "UPDATE agent_runs SET status = 'awaiting_approval' WHERE id = %s", (run_id,)
                )

    async def is_approved(self, run_id: str) -> bool:
        async with self._pool.connection() as conn:
            cur = await conn.execute(
                "SELECT 1 FROM approvals WHERE run_id = %s AND decision = 'approved'", (run_id,)
            )
            return await cur.fetchone() is not None


class RunService:
    def __init__(self, pool: AsyncConnectionPool, saver: AsyncPostgresSaver, brain: Brain):
        self._pool = pool
        self._saver = saver
        self._brain = brain
        self._tasks: dict[str, asyncio.Task] = {}
        self._graph = build_graph(brain, self._context, PostgresGate(pool)).compile(
            checkpointer=saver
        )

    def _context(self, state: State) -> RunContext:
        incident = Incident.model_validate(state["incident"])
        toolbox = ToolBox(self._pool, incident.window_start, incident.window_end)
        return RunContext(toolbox, PostgresRecorder(self._pool, state["run_id"]))

    async def start(self, incident_id: UUID) -> UUID:
        """Create a run and start working on it in the background."""
        run_id = uuid4()
        async with self._pool.connection() as conn:
            try:
                cur = await conn.execute(
                    "INSERT INTO agent_runs (id, incident_id, thread_id, model) "
                    "SELECT %s, id, %s, %s FROM incidents "
                    "WHERE id = %s AND window_start IS NOT NULL AND window_end IS NOT NULL",
                    (run_id, str(run_id), self._brain.name, incident_id),
                )
            except psycopg.errors.UniqueViolation as exc:
                raise Conflict("this incident already has a run in progress") from exc
            if not cur.rowcount:
                raise NotFound("incident not found")
        self._spawn(str(run_id))
        return run_id

    async def decide(
        self, approval_id: UUID, decision: Decision, decided_by: str, comment: str | None
    ) -> UUID:
        """Record a decision, exactly once, and let the run continue."""
        async with self._pool.connection() as conn:
            cur = await conn.execute(
                "UPDATE approvals SET decision = %s, decided_by = %s, comment = %s, "
                "decided_at = now() WHERE id = %s AND decision IS NULL RETURNING run_id",
                (decision, decided_by, comment, approval_id),
            )
            row = await cur.fetchone()
            if row is None:
                cur = await conn.execute("SELECT 1 FROM approvals WHERE id = %s", (approval_id,))
                if await cur.fetchone() is None:
                    raise NotFound("approval not found")
                raise Conflict("this plan has already been decided")
            await conn.execute("UPDATE agent_runs SET status = 'running' WHERE id = %s", row)
        self._spawn(str(row[0]))
        return row[0]

    async def recover(self) -> int:
        """Continue the runs that were in progress when the process stopped."""
        async with self._pool.connection() as conn:
            cur = await conn.execute("SELECT id FROM agent_runs WHERE status = 'running'")
            run_ids = [str(row[0]) for row in await cur.fetchall()]
        for run_id in run_ids:
            self._spawn(run_id)
        return len(run_ids)

    async def wait(self, run_id: UUID) -> None:
        """Wait until the run finishes or needs a decision."""
        if task := self._tasks.get(str(run_id)):
            await task

    async def close(self) -> None:
        """Stop working. Unfinished runs stay `running` and are recovered at the next start."""
        tasks = list(self._tasks.values())
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    def _spawn(self, run_id: str) -> None:
        previous = self._tasks.get(run_id)

        async def work() -> None:
            if previous:  # a decision can arrive just before the graph has finished pausing
                await previous
            await self._advance(run_id)

        task = asyncio.create_task(work())
        self._tasks[run_id] = task

        def forget(done: asyncio.Task) -> None:
            if self._tasks.get(run_id) is done:
                del self._tasks[run_id]

        task.add_done_callback(forget)

    async def _advance(self, run_id: str) -> None:
        """Drive the graph from its last checkpoint until it finishes or needs a decision."""
        config = {"configurable": {"thread_id": run_id}}
        try:
            while True:
                snapshot = await self._graph.aget_state(config)
                if not snapshot.values:
                    step: Any = await self._initial_state(run_id)
                elif not snapshot.next:
                    await self._finish(run_id, snapshot.values)
                    return
                elif snapshot.interrupts:
                    decision = await self._decision(run_id)
                    if decision is None:
                        await self._save_result(run_id, snapshot.values)
                        return
                    step = Command(resume=decision)
                else:
                    step = None  # continue from the checkpoint
                await self._graph.ainvoke(step, config)
        except Exception as exc:
            logger.exception("run %s failed", run_id)
            message = f"{type(exc).__name__}: {exc}"
            await PostgresRecorder(self._pool, run_id).record("system", "error", error=message)
            async with self._pool.connection() as conn:
                await conn.execute(
                    "UPDATE agent_runs SET status = 'failed', error = %s, finished_at = now() "
                    "WHERE id = %s",
                    (message, run_id),
                )

    async def _initial_state(self, run_id: str) -> State:
        async with (
            self._pool.connection() as conn,
            conn.cursor(row_factory=dict_row) as cur,
        ):
            await cur.execute(
                "SELECT i.id::text, i.title, i.description, i.severity, i.window_start, "
                "i.window_end FROM incidents i JOIN agent_runs r ON r.incident_id = i.id "
                "WHERE r.id = %s",
                (run_id,),
            )
            incident = Incident.model_validate(await cur.fetchone())
        return {"run_id": run_id, "incident": incident.model_dump(mode="json")}

    async def _decision(self, run_id: str) -> dict | None:
        async with (
            self._pool.connection() as conn,
            conn.cursor(row_factory=dict_row) as cur,
        ):
            await cur.execute(
                "SELECT decision, decided_by, comment FROM approvals "
                "WHERE run_id = %s AND decision IS NOT NULL",
                (run_id,),
            )
            return await cur.fetchone()

    async def _save_result(self, run_id: str, values: dict) -> None:
        keys = ("diagnosis", "plan", "decision", "executed")
        result = {key: values[key] for key in keys if key in values}
        async with self._pool.connection() as conn:
            await conn.execute(
                "UPDATE agent_runs SET result = %s WHERE id = %s", (Jsonb(result), run_id)
            )

    async def _finish(self, run_id: str, values: dict) -> None:
        await self._save_result(run_id, values)
        async with self._pool.connection() as conn:
            await conn.execute(
                "UPDATE agent_runs SET status = 'completed', finished_at = now() WHERE id = %s",
                (run_id,),
            )


@asynccontextmanager
async def run_service(
    database_url: str, pool: AsyncConnectionPool, brain: Brain
) -> AsyncIterator[RunService]:
    """A RunService with its own connection pool for LangGraph checkpoints."""
    options = {"autocommit": True, "prepare_threshold": 0, "row_factory": dict_row}
    async with AsyncConnectionPool(
        database_url, min_size=1, max_size=5, open=False, kwargs=options
    ) as checkpoint_pool:
        saver = AsyncPostgresSaver(checkpoint_pool)
        await saver.setup()
        service = RunService(pool, saver, brain)
        try:
            yield service
        finally:
            await service.close()
