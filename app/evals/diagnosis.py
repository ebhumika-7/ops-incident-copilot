"""Score the agents on every scenario against its ground truth.

    python -m app.evals.diagnosis

Add `--scenario ID` (repeatable) to run only some of them. Uses the model in LLM_MODEL, or the
rule-based baseline if that is empty. Each scenario runs through the real workflow on a
temporary incident; its plan is then rejected and the incident deleted. With a language model
this makes paid API calls.
"""

import argparse
import json
import re
from dataclasses import dataclass, fields
from uuid import UUID

from psycopg.rows import dict_row
from psycopg_pool import AsyncConnectionPool

from app.agents.brain import Brain, create_brain
from app.aio import run
from app.config import settings
from app.db import create_pool
from app.evals.retrieval import CASES
from app.runs import RunService, run_service
from app.sim.scenarios import SCENARIOS
from app.sim.types import Scenario
from app.sim.world import incident_window

EXPECTED_TOOLS = {"search_logs", "query_metrics", "recent_deploys", "search_runbooks"}
EVIDENCE = {case.scenario: case.relevant for case in CASES}


@dataclass(frozen=True)
class Score:
    """Each value is between 0 and 1."""

    root_cause: float  # right service and right category
    service: float
    category: float
    version: float  # right version blamed, or rightly none
    runbook: float
    evidence_recall: float  # share of the relevant log patterns the agents retrieved
    tool_success: float  # share of tool calls that were valid and succeeded
    tool_coverage: float  # share of the four tools that were used


def score(scenario: Scenario, result: dict, steps: list[dict]) -> Score:
    diagnosis, plan = result["diagnosis"], result["plan"]
    calls = [step for step in steps if step["step_type"] == "tool_call"]
    logs = "\n".join(
        row["message"]
        for call in calls
        if call["tool_name"] == "search_logs" and not call["error"]
        for row in call["output_data"]
    )
    patterns = EVIDENCE[scenario.id]
    service = diagnosis["culprit_service"] == scenario.culprit_service
    category = diagnosis["category"] == scenario.category
    return Score(
        root_cause=float(service and category),
        service=float(service),
        category=float(category),
        version=float(diagnosis["suspect_version"] == scenario.bad_version),
        runbook=float(plan["runbook_title"] == scenario.runbook_title),
        evidence_recall=sum(bool(re.search(p, logs, re.M)) for p in patterns) / len(patterns),
        tool_success=sum(not call["error"] for call in calls) / len(calls) if calls else 0.0,
        tool_coverage=len({c["tool_name"] for c in calls} & EXPECTED_TOOLS) / len(EXPECTED_TOOLS),
    )


def _cost(steps: list[dict]) -> str:
    calls = [step for step in steps if step["step_type"] == "llm_call"]
    tokens = sum((call["output_data"]["usage"] or {}).get("total_tokens", 0) for call in calls)
    return f"[{len(calls)} model calls, {tokens:,} tokens]"


async def _run_scenario(
    pool: AsyncConnectionPool, service: RunService, index: int, scenario: Scenario
) -> tuple[Score | None, str]:
    start, end = incident_window(index, scenario)
    async with pool.connection() as conn:
        cur = await conn.execute(
            "INSERT INTO incidents (title, description, severity, window_start, window_end) "
            "VALUES (%s, %s, %s, %s, %s) RETURNING id",
            (scenario.alert_title, scenario.alert_description, scenario.severity, start, end),
        )
        incident_id: UUID = (await cur.fetchone())[0]
    try:
        run_id = await service.start(incident_id)
        await service.wait(run_id)
        async with pool.connection() as conn, conn.cursor(row_factory=dict_row) as cur:
            await cur.execute(
                "SELECT r.status, r.result, r.error, a.id AS approval_id FROM agent_runs r "
                "LEFT JOIN approvals a ON a.run_id = r.id WHERE r.id = %s",
                (run_id,),
            )
            row = await cur.fetchone()
            await cur.execute(
                "SELECT step_type, tool_name, output_data, error FROM agent_steps "
                "WHERE run_id = %s ORDER BY seq",
                (run_id,),
            )
            steps = await cur.fetchall()
        cost = _cost(steps)
        if row["status"] != "awaiting_approval":
            return None, f"run {row['status']}: {row['error']} {cost}"
        await service.decide(row["approval_id"], "rejected", "evaluation", None)
        await service.wait(run_id)
        return score(scenario, row["result"], steps), (
            f"({row['result']['diagnosis']['category']}) "
            f"{row['result']['diagnosis']['root_cause']} {cost}"
        )
    finally:
        async with pool.connection() as conn:
            await conn.execute("DELETE FROM incidents WHERE id = %s", (incident_id,))


async def evaluate(
    database_url: str, pool: AsyncConnectionPool, brain: Brain, only: list[str] | None = None
) -> dict[str, tuple[Score | None, str]]:
    """Failed runs are kept, with no score, and count as zero in the averages."""
    async with run_service(database_url, pool, brain) as service:
        results = {}
        for index, scenario in enumerate(SCENARIOS):
            if only and scenario.id not in only:
                continue
            results[scenario.id] = await _run_scenario(pool, service, index, scenario)
        return results


def averages(results: dict[str, tuple[Score | None, str]]) -> dict[str, float]:
    return {
        f.name: sum(getattr(s, f.name) if s else 0.0 for s, _ in results.values()) / len(results)
        for f in fields(Score)
    }


def to_markdown(results: dict[str, tuple[Score | None, str]]) -> str:
    names = [f.name for f in fields(Score)]
    lines = [
        "| Scenario | " + " | ".join(name.replace("_", " ") for name in names) + " |",
        "|---" * (len(names) + 1) + "|",
    ]
    for scenario_id, (scored, _) in results.items():
        cells = [f"{getattr(scored, name):.2f}" if scored else "failed" for name in names]
        lines.append(f"| {scenario_id} | " + " | ".join(cells) + " |")
    means = averages(results)
    lines.append("| **Average** | " + " | ".join(f"**{means[name]:.2f}**" for name in names) + " |")
    return "\n".join(lines)


async def main() -> None:
    parser = argparse.ArgumentParser(description="Score the agents on the scenarios.")
    ids = [scenario.id for scenario in SCENARIOS]
    parser.add_argument("--scenario", action="append", choices=ids, metavar="ID")
    args = parser.parse_args()
    brain = create_brain(settings.llm_model)
    async with create_pool() as pool:
        results = await evaluate(settings.database_url, pool, brain, args.scenario)
    print(f"Agents: {brain.name}\n\n{to_markdown(results)}\n")
    print(json.dumps({key: text for key, (_, text) in results.items()}, indent=2))


if __name__ == "__main__":
    run(main())
