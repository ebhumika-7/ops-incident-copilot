"""Vector, keyword and hybrid search over log templates and runbooks.

Hybrid search merges the two rankings with Reciprocal Rank Fusion: each result scores
sum(1 / (60 + rank)), so agreement between rankings wins and raw scores never need to be
put on the same scale.
"""

import asyncio
from collections.abc import Hashable, Iterable, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Literal

import psycopg
from psycopg.rows import class_row, scalar_row

from app.retrieval.embeddings import embed_query

Mode = Literal["hybrid", "vector", "keyword"]
RRF_K = 60
CANDIDATES = 50  # how deep each ranking goes before fusion


@dataclass(frozen=True)
class LogGroup:
    """All events in the window that share one template."""

    template_id: int
    service: str
    level: str
    template: str
    sample: str
    count: int
    first_seen: datetime
    last_seen: datetime


@dataclass(frozen=True)
class Runbook:
    id: int
    title: str
    content: str


def rrf(rankings: Iterable[Sequence[Hashable]], k: int = RRF_K) -> list:
    scores: dict[Hashable, float] = {}
    for ranking in rankings:
        for rank, item in enumerate(ranking, start=1):
            scores[item] = scores.get(item, 0.0) + 1 / (k + rank)
    return sorted(scores, key=scores.__getitem__, reverse=True)


# plainto_tsquery joins words with AND, which matches almost nothing for a full sentence.
# Switching to OR lets ts_rank decide instead.
_OR_QUERY = """
    (SELECT replace(plainto_tsquery('english', %(query)s)::text, '&', '|')::tsquery AS q) parsed
"""

_EVENT_FILTER = """
    e.ts >= %(start)s AND e.ts <= %(end)s
    AND (%(service)s::text IS NULL OR e.service = %(service)s)
    AND (%(levels)s::text[] IS NULL OR e.level = ANY (%(levels)s))
"""

_LOG_VECTOR = f"""
    SELECT t.id FROM log_templates t
    WHERE EXISTS (SELECT 1 FROM log_events e WHERE e.template_id = t.id AND {_EVENT_FILTER})
    ORDER BY t.embedding <=> %(vector)s::vector, t.id LIMIT {CANDIDATES}
"""

_LOG_KEYWORD = f"""
    SELECT e.template_id FROM log_events e, {_OR_QUERY}
    WHERE e.template_id IS NOT NULL AND e.message_tsv @@ q AND {_EVENT_FILTER}
    GROUP BY e.template_id
    ORDER BY max(ts_rank(e.message_tsv, q)) DESC, e.template_id LIMIT {CANDIDATES}
"""

_LOG_FREQUENT = f"""
    SELECT e.template_id FROM log_events e
    WHERE e.template_id IS NOT NULL AND {_EVENT_FILTER}
    GROUP BY e.template_id ORDER BY count(*) DESC, e.template_id LIMIT %(limit)s
"""

# The sample is the event that best matches the query, so an exact id shows up in the result.
_LOG_GROUPS = f"""
    SELECT t.id AS template_id, t.service, t.template,
           (array_agg(e.level ORDER BY e.ts))[1] AS level,
           (array_agg(e.message ORDER BY ts_rank(e.message_tsv, q) DESC, e.ts))[1] AS sample,
           count(*) AS count, min(e.ts) AS first_seen, max(e.ts) AS last_seen
    FROM log_events e JOIN log_templates t ON t.id = e.template_id, {_OR_QUERY}
    WHERE t.id = ANY (%(ids)s) AND {_EVENT_FILTER}
    GROUP BY t.id
"""


async def search_logs(
    conn: psycopg.AsyncConnection,
    query: str | None,
    start: datetime,
    end: datetime,
    *,
    service: str | None = None,
    levels: list[str] | None = None,
    limit: int = 10,
    mode: Mode = "hybrid",
) -> list[LogGroup]:
    """Without a query, the most frequent groups come first."""
    params = {
        "query": query or "",
        "start": start,
        "end": end,
        "service": service,
        "levels": levels,
    }
    if query and query.strip():
        ids = await _ranked_ids(conn, _LOG_VECTOR, _LOG_KEYWORD, params, mode, limit)
    else:
        async with conn.cursor(row_factory=scalar_row) as cur:
            await cur.execute(_LOG_FREQUENT, {**params, "limit": limit})
            ids = await cur.fetchall()
    if not ids:
        return []
    async with conn.cursor(row_factory=class_row(LogGroup)) as cur:
        await cur.execute(_LOG_GROUPS, {**params, "ids": ids})
        groups = {group.template_id: group for group in await cur.fetchall()}
    return [groups[template_id] for template_id in ids]


_RUNBOOK_VECTOR = f"""
    SELECT id FROM runbooks WHERE embedding IS NOT NULL
    ORDER BY embedding <=> %(vector)s::vector, id LIMIT {CANDIDATES}
"""
_RUNBOOK_KEYWORD = f"""
    SELECT id FROM runbooks, {_OR_QUERY} WHERE content_tsv @@ q
    ORDER BY ts_rank(content_tsv, q) DESC, id LIMIT {CANDIDATES}
"""


async def search_runbooks(
    conn: psycopg.AsyncConnection, query: str, *, limit: int = 3, mode: Mode = "hybrid"
) -> list[Runbook]:
    ids = await _ranked_ids(conn, _RUNBOOK_VECTOR, _RUNBOOK_KEYWORD, {"query": query}, mode, limit)
    async with conn.cursor(row_factory=class_row(Runbook)) as cur:
        await cur.execute("SELECT id, title, content FROM runbooks WHERE id = ANY (%s)", (ids,))
        found = {runbook.id: runbook for runbook in await cur.fetchall()}
    return [found[runbook_id] for runbook_id in ids]


async def _ranked_ids(conn, vector_sql, keyword_sql, params, mode: Mode, limit: int) -> list[int]:
    rankings = []
    async with conn.cursor(row_factory=scalar_row) as cur:
        if mode != "keyword":
            vector = await asyncio.to_thread(embed_query, params["query"])
            await cur.execute(vector_sql, {**params, "vector": vector})
            rankings.append(await cur.fetchall())
        if mode != "vector":
            await cur.execute(keyword_sql, params)
            rankings.append(await cur.fetchall())
    return rrf(rankings)[:limit]
