import asyncio
from contextlib import asynccontextmanager
from uuid import UUID, uuid4

import pytest
from psycopg.rows import dict_row
from psycopg_pool import AsyncConnectionPool

from app.agents.baseline import BaselineBrain
from app.agents.llm import LLMError
from app.aio import run
from app.runs import Conflict, NotFound, run_service
from app.sim.world import build_world

pytestmark = pytest.mark.db
INCIDENTS = [incident.id for incident in build_world().incidents]


@asynccontextmanager
async def process(db_url, brain=None):
    """Everything one API process holds. Leaving the block is the process stopping."""
    async with AsyncConnectionPool(db_url, min_size=1, max_size=5, open=False) as pool:
        async with run_service(db_url, pool, brain or BaselineBrain()) as service:
            yield service, pool


async def fetch(pool, sql, *params):
    async with pool.connection() as conn, conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(sql, params)
        return await cur.fetchall()


async def get_run(pool, run_id: UUID) -> dict:
    return (await fetch(pool, "SELECT * FROM agent_runs WHERE id = %s", run_id))[0]


async def steps(pool, run_id: UUID) -> list[dict]:
    return await fetch(pool, "SELECT * FROM agent_steps WHERE run_id = %s ORDER BY seq", run_id)


async def approval_id(pool, run_id: UUID) -> UUID:
    return (await fetch(pool, "SELECT id FROM approvals WHERE run_id = %s", run_id))[0]["id"]


def executed(rows) -> list[dict]:
    return [row for row in rows if row["agent"] == "executor"]


def test_run_pauses_survives_a_restart_and_executes_only_after_approval(db_url):
    async def before():
        async with process(db_url) as (service, pool):
            run_id = await service.start(INCIDENTS[0])
            with pytest.raises(Conflict):
                await service.start(INCIDENTS[0])
            await service.wait(run_id)
            rows = await steps(pool, run_id)
            assert (await get_run(pool, run_id))["status"] == "awaiting_approval"
            assert not executed(rows)
            assert [row["seq"] for row in rows] == list(range(1, len(rows) + 1))
            return run_id

    async def after(run_id):
        async with process(db_url) as (service, pool):
            await service.recover()
            assert (await get_run(pool, run_id))["status"] == "awaiting_approval"
            approval = await approval_id(pool, run_id)
            await service.decide(approval, "approved", "tester", "go")
            with pytest.raises(Conflict):
                await service.decide(approval, "rejected", "tester", None)
            await service.wait(run_id)
            result = await get_run(pool, run_id)
            assert result["status"] == "completed" and result["finished_at"]
            assert result["result"]["decision"]["decided_by"] == "tester"
            rows = await steps(pool, run_id)
            assert len(executed(rows)) == len(result["result"]["plan"]["steps"])
            approved_at = next(row["seq"] for row in rows if row["step_type"] == "approval")
            assert approved_at < min(row["seq"] for row in executed(rows))

    run(after(run(before())))


def test_rejected_plan_never_executes(db_url):
    async def go():
        async with process(db_url) as (service, pool):
            run_id = await service.start(INCIDENTS[1])
            await service.wait(run_id)
            await service.decide(await approval_id(pool, run_id), "rejected", "tester", "no")
            await service.wait(run_id)
            assert (await get_run(pool, run_id))["status"] == "completed"
            assert not executed(await steps(pool, run_id))

    run(go())


def test_run_cut_off_midway_is_recovered(db_url):
    class SlowPlanner(BaselineBrain):
        async def plan_remediation(self, *args):
            await asyncio.sleep(60)

    async def before():
        async with process(db_url, SlowPlanner()) as (service, pool):
            run_id = await service.start(INCIDENTS[2])
            for _ in range(200):
                if any(r["agent"] == "root_cause_synthesizer" for r in await steps(pool, run_id)):
                    break
                await asyncio.sleep(0.05)
            await asyncio.sleep(0.2)  # let the synthesizer's checkpoint land
            return run_id

    async def after(run_id):
        async with process(db_url) as (service, pool):
            assert (await get_run(pool, run_id))["status"] == "running"
            assert await service.recover() == 1
            await service.wait(run_id)
            assert (await get_run(pool, run_id))["status"] == "awaiting_approval"
            decisions = [
                r["agent"] for r in await steps(pool, run_id) if r["agent"] == "supervisor"
            ]
            assert len(decisions) == 1  # finished work was not repeated
            await service.decide(await approval_id(pool, run_id), "rejected", "tester", None)
            await service.wait(run_id)

    run(after(run(before())))


def test_failures_are_stored_and_the_incident_can_be_retried(db_url):
    class Broken(BaselineBrain):
        async def diagnose(self, *args):
            raise LLMError("no answer")

    async def go():
        async with process(db_url, Broken()) as (service, pool):
            for _ in range(2):
                run_id = await service.start(INCIDENTS[3])
                await service.wait(run_id)
                result = await get_run(pool, run_id)
                assert result["status"] == "failed" and "no answer" in result["error"]
                assert (await steps(pool, run_id))[-1]["step_type"] == "error"
            with pytest.raises(NotFound):
                await service.start(uuid4())
            with pytest.raises(NotFound):
                await service.decide(uuid4(), "approved", "tester", None)

    run(go())
