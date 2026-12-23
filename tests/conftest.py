"""Shared fixtures.

Tests marked `db` need Postgres with pgvector. They wipe and reload data, so they only run
against the database named in TEST_DATABASE_URL, never the one the app is configured to use.
"""

import asyncio
import os
import sys

import psycopg
import pytest

from app.sim.generate import load
from app.sim.world import build_world

if sys.platform == "win32":  # async psycopg does not work with the default Windows event loop
    asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())

TEST_DATABASE_URL = os.environ.get("TEST_DATABASE_URL")


def pytest_collection_modifyitems(items):
    if not TEST_DATABASE_URL:
        for item in items:
            if "db" in item.keywords:
                item.add_marker(pytest.mark.skip(reason="TEST_DATABASE_URL is not set"))


@pytest.fixture(scope="session")
def db_url() -> str:
    """A database with the synthetic world loaded and indexed."""
    from app.ingest.pipeline import ingest
    from app.migrate import migrate

    migrate(TEST_DATABASE_URL)
    with psycopg.connect(TEST_DATABASE_URL) as conn:
        load(conn, build_world())
    ingest(TEST_DATABASE_URL)
    return TEST_DATABASE_URL
