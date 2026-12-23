"""Load the synthetic incident world into Postgres.

Run it inside the api container:

    python -m app.sim.generate [--seed 42]

It creates or updates the schema, wipes the world tables (and anything that depends on them, such
as agent runs) and reloads them, then groups and embeds the logs and runbooks so they can be
searched. The same seed always produces the same data.
"""

import argparse

import psycopg
from psycopg.types.json import Jsonb

from app.config import settings
from app.ingest.pipeline import ingest
from app.migrate import migrate
from app.sim.world import World, build_world

WIPE_SQL = (
    "TRUNCATE approvals, agent_steps, agent_runs, incidents, deployments, metrics, "
    "log_events, log_templates, runbooks, services RESTART IDENTITY CASCADE"
)
TABLES = ("services", "log_events", "metrics", "deployments", "runbooks", "incidents")


def load(conn: psycopg.Connection, world: World) -> None:
    with conn.cursor() as cur:
        cur.execute(WIPE_SQL)
        cur.executemany(
            "INSERT INTO services (name, tier, owner_team) VALUES (%s, %s, %s)",
            [(s.name, s.tier, s.owner_team) for s in world.services],
        )
        cur.executemany(
            "INSERT INTO runbooks (title, content) VALUES (%s, %s)",
            [(r.title, r.content) for r in world.runbooks],
        )
        cur.executemany(
            "INSERT INTO deployments (ts, service, version, summary) VALUES (%s, %s, %s, %s)",
            [(d.ts, d.service, d.version, d.summary) for d in world.deployments],
        )
        cur.executemany(
            "INSERT INTO log_events (ts, service, level, message, attributes) "
            "VALUES (%s, %s, %s, %s, %s)",
            [(r.ts, r.service, r.level, r.message, Jsonb(r.attributes)) for r in world.logs],
        )
        cur.executemany(
            "INSERT INTO metrics (ts, service, metric, value) VALUES (%s, %s, %s, %s)",
            [(m.ts, m.service, m.metric, m.value) for m in world.metrics],
        )
        cur.executemany(
            "INSERT INTO incidents "
            "(id, title, description, severity, window_start, window_end, created_at) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s)",
            [
                (
                    i.id,
                    i.title,
                    i.description,
                    i.severity,
                    i.window_start,
                    i.window_end,
                    i.created_at,
                )
                for i in world.incidents
            ],
        )


def report(conn: psycopg.Connection, seed: int) -> None:
    print(f"Loaded synthetic world (seed {seed})")
    with conn.cursor() as cur:
        for table in TABLES:
            row = cur.execute(f"SELECT count(*) FROM {table}").fetchone()
            print(f"  {table:<12}{row[0]:>8,}")
        print("\nIncidents:")
        cur.execute("SELECT severity, window_start, title FROM incidents ORDER BY window_start")
        for severity, window_start, title in cur.fetchall():
            print(f"  {severity}  {window_start:%Y-%m-%d %H:%M}  {title}")


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Load the synthetic incident world.")
    parser.add_argument("--seed", type=int, default=42, help="random seed (default: 42)")
    args = parser.parse_args(argv)

    migrate(settings.database_url)
    world = build_world(args.seed)
    with psycopg.connect(settings.database_url) as conn:
        load(conn, world)
        report(conn, args.seed)
    print("\nIndexed for search:")
    for name, count in ingest(settings.database_url).items():
        print(f"  {name:<20}{count:>8,}")


if __name__ == "__main__":
    main()
