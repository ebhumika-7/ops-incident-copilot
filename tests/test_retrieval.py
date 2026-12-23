import re

import psycopg
import pytest

from app.aio import run
from app.evals.retrieval import CASES, evaluate
from app.ingest.pipeline import ingest
from app.ingest.templates import to_template
from app.migrate import migrate
from app.retrieval.search import rrf, search_logs
from app.sim.scenarios import SCENARIOS
from app.sim.world import build_world, incident_window


@pytest.mark.parametrize(
    ("message", "template"),
    [
        ("order ORD-123456 confirmed", "order <id> confirmed"),
        ("returned 503 for POST /checkout (30123ms)", "returned 503 for POST /checkout (<n>ms)"),
        ("service started version v2.14.0", "service started version v2.14.0"),
        ("search?q=shoes 200 412ms client=203.0.113.45", "search?q=<term> <n> <n>ms client=<ip>"),
        ("statement timeout after 8000ms", "statement timeout after <n>ms"),
    ],
)
def test_template_masks_only_values_that_vary(message, template):
    assert to_template(message) == template


def test_templates_collapse_the_logs():
    logs = build_world().logs
    assert len({(row.service, to_template(row.message)) for row in logs}) < 200


def test_rrf_prefers_agreement():
    assert rrf([["a", "b", "c"], ["b", "d", "a"]])[0] == "b"
    assert rrf([[], []]) == []


def test_every_relevant_pattern_matches_a_log_line():
    messages = [row.message for row in build_world().logs]
    for case in CASES:
        for pattern in case.relevant:
            assert any(re.search(pattern, message) for message in messages), pattern


@pytest.mark.db
def test_migrate_and_ingest_are_idempotent(db_url):
    assert migrate(db_url) == []
    assert set(ingest(db_url).values()) == {0}


@pytest.mark.db
def test_retrieval_modes(db_url):
    async def go():
        async with await psycopg.AsyncConnection.connect(db_url) as conn:
            return await evaluate(conn)

    results = run(go())
    # A floor, so a broken ranking fails the build. The measured values are in the README.
    assert results["hybrid"]["log recall@5"] >= 0.5
    assert results["hybrid"]["log recall@5"] >= results["keyword"]["log recall@5"]


@pytest.mark.db
def test_search_respects_filters_and_finds_exact_values(db_url):
    start, end = incident_window(5, SCENARIOS[5])

    async def go():
        async with await psycopg.AsyncConnection.connect(db_url) as conn:
            exact = await search_logs(conn, "203.0.113.45", start, end, limit=3)
            errors = await search_logs(
                conn, "requests rejected", start, end, service="api-gateway", levels=["ERROR"]
            )
            nothing = await search_logs(conn, "anything", end, start)
            return exact, errors, nothing

    exact, errors, nothing = run(go())
    assert any("203.0.113.45" in group.sample for group in exact)
    assert errors and {(g.service, g.level) for g in errors} == {("api-gateway", "ERROR")}
    assert all(start <= g.first_seen <= g.last_seen <= end for g in errors)
    assert nothing == []
