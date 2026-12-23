"""Compare vector-only, keyword-only and hybrid retrieval on the scenarios.

    python -m app.evals.retrieval

Queries are written the way an engineer would describe the problem, mostly without the exact
words in the logs. `relevant` lists the log lines that count as evidence for each scenario.
"""

import re
from dataclasses import dataclass

import psycopg

from app.aio import run
from app.config import settings
from app.retrieval.search import Mode, search_logs, search_runbooks
from app.sim.scenarios import SCENARIOS
from app.sim.world import ANCHOR, incident_window

MODES: tuple[Mode, ...] = ("vector", "keyword", "hybrid")
K = 5


@dataclass(frozen=True)
class Case:
    scenario: str
    queries: tuple[str, ...]
    relevant: tuple[str, ...]  # one regex per distinct log template


CASES = (
    Case(
        "checkout-connection-leak",
        (
            "database connections not being released",
            "cannot get a DB connection, requests waiting",
            "why are orders failing to save",
        ),
        (
            r"^Connection leak detection triggered",
            r"^connection pool utilization",
            r"^timeout acquiring connection from pool",
            r"^HikariPool-1 - Connection is not available",
            r"unable to acquire JDBC connection",
        ),
    ),
    Case(
        "notification-memory-leak",
        (
            "process ran out of RAM and was killed",
            "memory growing until the container dies",
            "unbounded backlog of emails",
        ),
        (r"^retry queue size", r"^heap usage at", r"OutOfMemoryError", r"OOMKilled"),
    ),
    Case(
        "payments-bad-deploy",
        (
            "exception in payment code after release",
            "wallet payments failing",
            "null reference while handling a payment method",
        ),
        (
            r"^NullPointerException",
            r"authorization failed: internal error",
            r"payments-service returned 500",
        ),
    ),
    Case(
        "inventory-missing-index",
        (
            "database queries became very slow",
            "full table scan on stock lookup",
            "calls to a dependency are timing out",
        ),
        (
            r"^slow query detected",
            r"^statement timeout",
            r"^inventory-service call timed out",
            r"DROP INDEX",
        ),
    ),
    Case(
        "auth-certificate-expiry",
        (
            "SSL cert is no longer valid",
            "secure connection to the login service cannot be established",
            "automatic certificate renewal broken",
        ),
        (
            r"^certificate renewal job failed",
            r"^TLS certificate for .* expires",
            r"^serving expired TLS certificate",
            r"^auth token validation failed: TLS handshake",
            r"^failed to call auth-service: remote error: tls",
            r"^service token request to auth-service failed: TLS",
        ),
    ),
    Case(
        "gateway-traffic-surge",
        (
            "too many requests overwhelming the gateway",
            "cannot scale out any further",
            "one client hammering search",
        ),
        (
            r"^GET /api/v1/search",
            r"^worker pool saturated",
            r"^autoscaler: desired replicas",
            r"^request queue full",
        ),
    ),
)


async def evaluate(conn: psycopg.AsyncConnection) -> dict[Mode, dict[str, float]]:
    scenarios = {scenario.id: (index, scenario) for index, scenario in enumerate(SCENARIOS)}
    results = {}
    for mode in MODES:
        recalls, reciprocal_ranks, runbook_hits = [], [], []
        for case in CASES:
            index, scenario = scenarios[case.scenario]
            start, end = incident_window(index, scenario)
            for query in case.queries:
                groups = await search_logs(conn, query, start, end, limit=K, mode=mode)
                hits = [any(re.search(p, g.sample) for p in case.relevant) for g in groups]
                recalls.append(sum(hits) / min(K, len(case.relevant)))
                reciprocal_ranks.append(1 / (hits.index(True) + 1) if True in hits else 0.0)
                top = await search_runbooks(conn, query, limit=1, mode=mode)
                runbook_hits.append(bool(top) and top[0].title == scenario.runbook_title)
        results[mode] = {
            f"log recall@{K}": sum(recalls) / len(recalls),
            "log MRR": sum(reciprocal_ranks) / len(reciprocal_ranks),
            "runbook top-1": sum(runbook_hits) / len(runbook_hits),
        }
    return results


def to_markdown(results: dict[Mode, dict[str, float]]) -> str:
    names = list(next(iter(results.values())))
    lines = ["| Retrieval | " + " | ".join(names) + " |", "|---" * (len(names) + 1) + "|"]
    for mode, scores in results.items():
        lines.append(f"| {mode} | " + " | ".join(f"{scores[n]:.2f}" for n in names) + " |")
    return "\n".join(lines)


async def main() -> None:
    async with await psycopg.AsyncConnection.connect(settings.database_url) as conn:
        results = await evaluate(conn)
    print(
        f"{sum(len(case.queries) for case in CASES)} queries, data anchored at {ANCHOR:%Y-%m-%d}\n"
    )
    print(to_markdown(results))


if __name__ == "__main__":
    run(main())
