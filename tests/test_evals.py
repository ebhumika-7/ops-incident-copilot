import pytest
from psycopg_pool import AsyncConnectionPool

from app.agents.baseline import BaselineBrain
from app.aio import run
from app.evals.diagnosis import averages, evaluate, score, to_markdown
from app.sim.scenarios import SCENARIOS


def test_score_checks_against_ground_truth():
    scenario = SCENARIOS[2]
    diagnosis = {
        "culprit_service": scenario.culprit_service,
        "category": "other",
        "suspect_version": scenario.bad_version,
    }
    result = {"diagnosis": diagnosis, "plan": {"runbook_title": None}}
    message = "NullPointerException: Cannot invoke"
    steps = [
        {
            "step_type": "tool_call",
            "tool_name": "search_logs",
            "output_data": [{"message": message}],
            "error": None,
        },
        {"step_type": "tool_call", "tool_name": "nope", "output_data": None, "error": "unknown"},
    ]
    scored = score(scenario, result, steps)
    assert (scored.service, scored.category, scored.root_cause) == (1, 0, 0)
    assert (scored.version, scored.runbook) == (1, 0)
    assert scored.evidence_recall == pytest.approx(1 / 3)
    assert (scored.tool_success, scored.tool_coverage) == (0.5, 0.25)
    assert averages({"a": (scored, ""), "b": (None, "failed")})["service"] == 0.5


@pytest.mark.db
def test_baseline_evaluation(db_url):
    async def go():
        async with AsyncConnectionPool(db_url, min_size=1, max_size=5, open=False) as pool:
            results = await evaluate(db_url, pool, BaselineBrain())
            async with pool.connection() as conn:
                cur = await conn.execute(
                    "SELECT count(*) FROM approvals WHERE decided_by = %s", ("evaluation",)
                )
                assert (await cur.fetchone())[0] == 0  # temporary incidents are removed
            return results

    results = run(go())
    assert all(scored for scored, _ in results.values()), to_markdown(results)
    assert averages(results)["root_cause"] >= 0.8
