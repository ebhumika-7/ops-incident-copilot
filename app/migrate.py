"""Apply the SQL files in db/migrations, in order, once each.

    python -m app.migrate

The API also runs this at startup. Databases created before this module existed (when Postgres
applied 001 itself) are recognised and continue from 002.
"""

import logging
from pathlib import Path

import psycopg

from app.config import settings

MIGRATIONS_DIR = Path(__file__).resolve().parent.parent / "db" / "migrations"
LOCK_KEY = 7_204_110  # arbitrary; keeps two processes from migrating at the same time
logger = logging.getLogger("ops_copilot.migrate")


def migrate(database_url: str) -> list[str]:
    """Apply pending migrations in one transaction and return their names."""
    applied = []
    with psycopg.connect(database_url) as conn:
        conn.execute("SELECT pg_advisory_xact_lock(%s)", (LOCK_KEY,))
        conn.execute(
            "CREATE TABLE IF NOT EXISTS schema_migrations ("
            "name text PRIMARY KEY, applied_at timestamptz NOT NULL DEFAULT now())"
        )
        done = {row[0] for row in conn.execute("SELECT name FROM schema_migrations")}
        if not done and conn.execute("SELECT to_regclass('public.services')").fetchone()[0]:
            conn.execute("INSERT INTO schema_migrations (name) VALUES ('001_schema.sql')")
            done.add("001_schema.sql")
        for path in sorted(MIGRATIONS_DIR.glob("*.sql")):
            if path.name in done:
                continue
            conn.execute(path.read_text(encoding="utf-8"))
            conn.execute("INSERT INTO schema_migrations (name) VALUES (%s)", (path.name,))
            applied.append(path.name)
            logger.info("applied migration %s", path.name)
    return applied


if __name__ == "__main__":
    names = migrate(settings.database_url)
    print("Applied: " + (", ".join(names) or "nothing, already up to date"))
