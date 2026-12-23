from datetime import UTC, datetime, timedelta

import psycopg
import pytest
from psycopg_pool import AsyncConnectionPool

from app.aio import run
from app.sim.scenarios import SCENARIOS
from app.sim.world import incident_window
from app.tools import toolbox
from app.tools.toolbox import TOOLS, ToolBox, ToolError, summarize

START, END = incident_window(0, SCENARIOS[0])


def call(db_url, name, **args):
    async def go():
        async with AsyncConnectionPool(db_url, min_size=1, open=False) as pool:
            return await ToolBox(pool, START, END).call(name, args)

    return run(go())


def invalid(name, **args):
    """Arguments that must be rejected before the database is touched (there is no pool)."""
    with pytest.raises(ToolError) as error:
        run(ToolBox(None, START, END).call(name, args))
    return str(error.value)


def test_invalid_calls_are_rejected():
    assert "unknown tool" in invalid("drop_tables")
    assert "limit" in invalid("search_logs", query="x", limit=1000)
    assert "query" in invalid("search_runbooks", query="")
    assert "metric" in invalid("query_metrics", metric="secrets; DROP TABLE metrics")
    assert "sql" in invalid("recent_deploys", sql="SELECT 1")


def test_schemas_are_complete():
    for tool in TOOLS.values():
        function = tool.schema()["function"]
        assert function["description"] and function["parameters"]["properties"]


def test_summarize_finds_the_start_of_a_sustained_change():
    t0 = datetime(2026, 1, 1, tzinfo=UTC)
    values = [10.0] * 30 + [40.0] * 10
    values[5] = 99.0  # a single spike is not a sustained change
    summary = summarize([(t0 + timedelta(minutes=i), v) for i, v in enumerate(values)])
    assert summary["baseline"] == 10
    assert summary["sustained_change_since"] == "2026-01-01T00:30:00Z"


@pytest.mark.db
def test_tools_return_evidence(db_url):
    logs = call(db_url, "search_logs", query="connection pool timeout", levels=["ERROR"], limit=5)
    assert 0 < len(logs) <= 5 and any("pool" in row["message"] for row in logs)
    frequent = call(db_url, "search_logs", service="checkout-service", levels=["ERROR"], limit=3)
    counts = [row["count"] for row in frequent]
    assert len(counts) == 3 and counts == sorted(counts, reverse=True)
    assert call(db_url, "search_logs", query="", levels=["ERROR"], limit=1)
    metric = call(db_url, "query_metrics", metric="db_connections", service="checkout-service")[0]
    assert metric["max"] > 90 and metric["sustained_change_since"]
    assert len(metric["series"]) <= toolbox.MAX_SERIES_POINTS
    assert len(call(db_url, "query_metrics", metric="latency_p95_ms")) == 6
    overview = call(db_url, "query_metrics")
    assert {"checkout-service", "api-gateway"} <= {row["service"] for row in overview}
    assert all(row["sustained_change_since"] and "series" not in row for row in overview)
    assert "v2.14.0" in {row["version"] for row in call(db_url, "recent_deploys")}
    assert call(db_url, "search_runbooks", query="connection pool exhausted", limit=1)


@pytest.mark.db
def test_injection_text_is_only_data(db_url):
    text = "'; DROP TABLE log_events; --"
    assert call(db_url, "recent_deploys", service=text) == []
    assert call(db_url, "query_metrics", metric="cpu_pct", service=text) == []
    call(db_url, "search_logs", query=text)
    with psycopg.connect(db_url) as conn:
        assert conn.execute("SELECT count(*) FROM log_events").fetchone()[0] > 0


@pytest.mark.db
def test_time_limits(db_url):
    with pytest.raises(ToolError, match="24 hours"):
        call(db_url, "recent_deploys", start=(START - timedelta(days=3)).isoformat())
    with pytest.raises(ToolError, match="before end"):
        call(db_url, "recent_deploys", start=(END + timedelta(hours=1)).isoformat())
    later = call(db_url, "recent_deploys", end=(END + timedelta(hours=20)).isoformat())
    assert all(row["ts"] <= END.isoformat().replace("+00:00", "Z") for row in later)


@pytest.mark.db
def test_tools_cannot_write_or_read_run_data_and_time_out(db_url, monkeypatch):
    statement = {}

    async def hostile(box, conn, args):
        await conn.execute(statement["sql"])

    tool = toolbox.Tool("hostile", "", TOOLS["recent_deploys"].args, hostile)
    monkeypatch.setitem(TOOLS, "hostile", tool)
    monkeypatch.setattr(toolbox, "STATEMENT_TIMEOUT_MS", 100)
    for sql, message in (
        ("DELETE FROM log_events", "database error"),
        ("SELECT * FROM approvals", "InsufficientPrivilege"),
        ("SELECT pg_sleep(5)", "took too long"),
    ):
        statement["sql"] = sql
        with pytest.raises(ToolError, match=message):
            call(db_url, "hostile")
