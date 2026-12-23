"""Tool implementations and the guard rails around them.

Every call runs in its own read-only transaction as `copilot_reader`, with a statement timeout,
parameterized SQL and capped results. Nothing after the incident window is visible, because in a
real incident it would not have happened yet.
"""

from collections.abc import Awaitable, Callable
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta
from statistics import mean, median
from typing import Any, get_args

import psycopg
from psycopg.rows import dict_row
from psycopg_pool import AsyncConnectionPool
from pydantic import ValidationError

from app.retrieval import search
from app.tools.args import (
    Metric,
    QueryMetricsArgs,
    RecentDeploysArgs,
    SearchLogsArgs,
    SearchRunbooksArgs,
    TimeRangeArgs,
    ToolArgs,
)

STATEMENT_TIMEOUT_MS = 5000
MAX_RANGE = timedelta(hours=24)
MAX_METRIC_ROWS = 10_000  # 24h of one metric for every service is 8,640
MAX_SERIES_POINTS = 30
MAX_DEPLOYS = 20
MAX_TEXT = 400
SUSTAINED_MINUTES = 5


class ToolError(Exception):
    """The call was invalid or failed. The message is safe to show to the model."""


@dataclass(frozen=True)
class Tool:
    name: str
    description: str
    args: type[ToolArgs]
    run: Callable[["ToolBox", psycopg.AsyncConnection, Any], Awaitable[Any]]

    def schema(self) -> dict:
        """OpenAI-style function definition, which LangChain converts for every provider."""
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": self.args.model_json_schema(),
            },
        }


class ToolBox:
    """The tools, bound to one incident's time window."""

    def __init__(self, pool: AsyncConnectionPool, window_start: datetime, window_end: datetime):
        self._pool = pool
        self.window_start = window_start
        self.window_end = window_end

    async def call(self, name: str, arguments: dict) -> Any:
        """Validate and run one tool. Returns JSON-compatible data or raises ToolError."""
        tool = TOOLS.get(name)
        if tool is None:
            raise ToolError(f"unknown tool {name!r}; available: {', '.join(TOOLS)}")
        try:
            args = tool.args.model_validate(arguments)
        except ValidationError as exc:
            problems = "; ".join(
                f"{'.'.join(map(str, e['loc'])) or 'arguments'}: {e['msg']}" for e in exc.errors()
            )
            raise ToolError(f"invalid arguments: {problems}") from exc
        try:
            async with self._pool.connection() as conn, conn.transaction():
                await conn.execute("SET TRANSACTION READ ONLY")
                await conn.execute("SET LOCAL ROLE copilot_reader")
                await conn.execute(f"SET LOCAL statement_timeout = {STATEMENT_TIMEOUT_MS}")
                return await tool.run(self, conn, args)
        except psycopg.errors.QueryCanceled as exc:
            raise ToolError("the query took too long; narrow the time range") from exc
        except psycopg.Error as exc:
            raise ToolError(f"database error ({type(exc).__name__})") from exc

    def _range(self, args: TimeRangeArgs) -> tuple[datetime, datetime]:
        end = min(args.end or self.window_end, self.window_end)
        start = args.start or min(self.window_start, end)
        if start > end:
            raise ToolError(f"start must be before end, and end is capped at {_iso(end)}")
        if end - start > MAX_RANGE:
            raise ToolError("time range is limited to 24 hours")
        return start, end


def _iso(ts: datetime) -> str:
    return ts.isoformat().replace("+00:00", "Z")


async def _search_logs(box: ToolBox, conn: psycopg.AsyncConnection, args: SearchLogsArgs):
    start, end = box._range(args)
    groups = await search.search_logs(
        conn, args.query, start, end, service=args.service, levels=args.levels, limit=args.limit
    )
    return [
        {
            "service": group.service,
            "level": group.level,
            "message": group.sample[:MAX_TEXT],
            "count": group.count,
            "first_seen": _iso(group.first_seen),
            "last_seen": _iso(group.last_seen),
        }
        for group in groups
    ]


async def _query_metrics(box: ToolBox, conn: psycopg.AsyncConnection, args: QueryMetricsArgs):
    if args.metric is None:
        overview = []
        for metric in get_args(Metric):
            rows = await _query_metrics(box, conn, args.model_copy(update={"metric": metric}))
            overview += [row for row in rows if row["sustained_change_since"]]
        for row in overview:
            row.pop("series", None)
        return overview
    start, end = box._range(args)
    cur = await conn.execute(
        "SELECT service, ts, value FROM metrics "
        "WHERE metric = %s AND ts >= %s AND ts <= %s AND (%s::text IS NULL OR service = %s) "
        "ORDER BY service, ts LIMIT %s",
        (args.metric, start, end, args.service, args.service, MAX_METRIC_ROWS),
    )
    series: dict[str, list[tuple[datetime, float]]] = {}
    for service, ts, value in await cur.fetchall():
        series.setdefault(service, []).append((ts, value))
    result = []
    for service, points in series.items():
        row = {"service": service, "metric": args.metric, **summarize(points)}
        if args.service:
            row["series"] = _downsample(points)
        result.append(row)
    return result


def summarize(points: list[tuple[datetime, float]]) -> dict:
    """Compare a series with its own start: the baseline is the median of the first fifth."""
    values = [value for _, value in points]
    baseline = median(values[: max(1, len(values) // 5)])
    changed_at = None
    streak = 0
    for ts, value in points:
        streak = streak + 1 if value > baseline * 1.5 or value < baseline * 0.5 else 0
        if streak == SUSTAINED_MINUTES:
            changed_at = ts - timedelta(minutes=SUSTAINED_MINUTES - 1)
            break
    return {
        "baseline": round(baseline, 2),
        "min": min(values),
        "max": max(values),
        "last": values[-1],
        "sustained_change_since": _iso(changed_at) if changed_at else None,
    }


def _downsample(points: list[tuple[datetime, float]]) -> list[dict]:
    size = -(-len(points) // MAX_SERIES_POINTS)
    chunks = [points[i : i + size] for i in range(0, len(points), size)]
    return [{"ts": _iso(c[0][0]), "avg": round(mean(v for _, v in c), 2)} for c in chunks]


async def _recent_deploys(box: ToolBox, conn: psycopg.AsyncConnection, args: RecentDeploysArgs):
    start, end = box._range(args)
    async with conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(
            "SELECT ts, service, version, summary FROM deployments "
            "WHERE ts >= %s AND ts <= %s AND (%s::text IS NULL OR service = %s) "
            "ORDER BY ts DESC LIMIT %s",
            (start, end, args.service, args.service, MAX_DEPLOYS),
        )
        return [{**row, "ts": _iso(row["ts"])} for row in await cur.fetchall()]


async def _search_runbooks(box: ToolBox, conn: psycopg.AsyncConnection, args: SearchRunbooksArgs):
    return [
        asdict(book) for book in await search.search_runbooks(conn, args.query, limit=args.limit)
    ]


TOOLS = {
    tool.name: tool
    for tool in (
        Tool(
            "search_logs",
            "Search logs by meaning and by keyword. Similar lines are grouped: each result has an "
            "example message, how often it occurred, and when it was first and last seen.",
            SearchLogsArgs,
            _search_logs,
        ),
        Tool(
            "query_metrics",
            "Without a metric: every sustained change on any service, the best place to start. "
            "With a metric: each service gets a baseline (from the start of the range), min, "
            "max, last value and when a sustained change began. Name a service to get its series.",
            QueryMetricsArgs,
            _query_metrics,
        ),
        Tool(
            "recent_deploys",
            "List deployments, newest first.",
            RecentDeploysArgs,
            _recent_deploys,
        ),
        Tool(
            "search_runbooks",
            "Find runbooks for a set of symptoms or a suspected cause.",
            SearchRunbooksArgs,
            _search_runbooks,
        ),
    )
}
