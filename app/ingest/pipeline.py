"""Group logs into templates and embed templates and runbooks.

    python -m app.ingest.pipeline

Safe to run again: only rows that have not been processed yet are touched.
"""

import psycopg

from app.config import settings
from app.ingest.templates import to_template
from app.retrieval.embeddings import embed_documents


def ingest_logs(conn: psycopg.Connection) -> tuple[int, int]:
    """Link every new log event to a template. Returns (events linked, templates created)."""
    pending = conn.execute(
        "SELECT id, service, message FROM log_events WHERE template_id IS NULL"
    ).fetchall()
    known = {
        (service, template): template_id
        for template_id, service, template in conn.execute(
            "SELECT id, service, template FROM log_templates"
        )
    }
    keys = {event_id: (service, to_template(text)) for event_id, service, text in pending}
    new = sorted(set(keys.values()) - known.keys())
    vectors = embed_documents([f"{service}: {template}" for service, template in new])
    for (service, template), vector in zip(new, vectors, strict=True):
        known[service, template] = conn.execute(
            "INSERT INTO log_templates (service, template, embedding) VALUES (%s, %s, %s::vector) "
            "RETURNING id",
            (service, template, vector),
        ).fetchone()[0]

    if keys:
        conn.execute("CREATE TEMP TABLE links (event_id bigint, template_id bigint) ON COMMIT DROP")
        with conn.cursor().copy("COPY links FROM STDIN") as copy:
            for event_id, key in keys.items():
                copy.write_row((event_id, known[key]))
        conn.execute(
            "UPDATE log_events e SET template_id = l.template_id "
            "FROM links l WHERE e.id = l.event_id"
        )
    return len(keys), len(new)


def ingest_runbooks(conn: psycopg.Connection) -> int:
    rows = conn.execute(
        "SELECT id, title, content FROM runbooks WHERE embedding IS NULL"
    ).fetchall()
    vectors = embed_documents([f"{title}\n{content}" for _, title, content in rows])
    for (runbook_id, _, _), vector in zip(rows, vectors, strict=True):
        conn.execute(
            "UPDATE runbooks SET embedding = %s::vector WHERE id = %s", (vector, runbook_id)
        )
    return len(rows)


def ingest(database_url: str) -> dict[str, int]:
    with psycopg.connect(database_url) as conn:
        events, templates = ingest_logs(conn)
        runbooks = ingest_runbooks(conn)
    with psycopg.connect(database_url, autocommit=True) as conn:
        conn.execute("ANALYZE log_events, log_templates, runbooks")
    return {"log events": events, "new log templates": templates, "runbooks": runbooks}


if __name__ == "__main__":
    for name, count in ingest(settings.database_url).items():
        print(f"  {name:<20}{count:>8,}")
