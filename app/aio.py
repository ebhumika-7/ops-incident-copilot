"""Run async code from the command line."""

import asyncio
import sys
from collections.abc import Coroutine
from typing import Any


def run(coro: Coroutine) -> Any:
    """asyncio.run, but with the selector loop on Windows, which async psycopg requires."""
    factory = asyncio.SelectorEventLoop if sys.platform == "win32" else None
    with asyncio.Runner(loop_factory=factory) as runner:
        return runner.run(coro)
