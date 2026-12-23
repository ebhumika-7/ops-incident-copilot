"""Record what each agent does. One record per LLM call, tool call, decision or error."""

import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any, Protocol

from app.tools.toolbox import ToolBox, ToolError


class Recorder(Protocol):
    async def record(
        self,
        agent: str,
        step_type: str,
        *,
        tool_name: str | None = None,
        input_data: Any = None,
        output_data: Any = None,
        latency_ms: int | None = None,
        error: str | None = None,
    ) -> None: ...


@dataclass
class MemoryRecorder:
    """Keeps steps in a list, for tests."""

    steps: list[dict] = field(default_factory=list)

    async def record(self, agent: str, step_type: str, **details: Any) -> None:
        self.steps.append({"agent": agent, "step_type": step_type, **details})


async def timed(call: Callable[[], Awaitable[Any]]) -> tuple[Any, int]:
    started = time.perf_counter()
    result = await call()
    return result, round((time.perf_counter() - started) * 1000)


@dataclass(frozen=True)
class RunContext:
    """What an agent needs to act within one run."""

    toolbox: ToolBox
    recorder: Recorder

    async def call_tool(self, agent: str, name: str, arguments: dict) -> Any:
        """Run a tool and record the call, whether it succeeds or fails."""
        started = time.perf_counter()
        result, error = None, None
        try:
            result = await self.toolbox.call(name, arguments)
            return result
        except ToolError as exc:
            error = str(exc)
            raise
        finally:
            await self.recorder.record(
                agent,
                "tool_call",
                tool_name=name,
                input_data=arguments,
                output_data=result,
                latency_ms=round((time.perf_counter() - started) * 1000),
                error=error,
            )
