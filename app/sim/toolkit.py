"""Helpers the scenarios use to inject failures into the baseline world."""

from __future__ import annotations

import math
import random
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from app.sim.types import DeployRow, LogRow

SPAN_MINUTES = 180  # every scenario covers three hours of data

# An effect turns the normal metric value at a given minute into the value during a failure.
Effect = Callable[[int, float], float]
# Events per minute: either a fixed number or a function of the minute.
Rate = float | Callable[[int], float]


def ramp(start: int, end: int, target: float) -> Effect:
    """Move linearly from the normal value to `target` between minutes `start` and `end`."""

    def apply(minute: int, value: float) -> float:
        if minute <= start:
            return value
        if minute >= end:
            return target
        return value + (target - value) * (minute - start) / (end - start)

    return apply


def scale(start: int, end: int, factor: float) -> Effect:
    """Multiply the normal value by a factor that moves from 1 to `factor` over the interval."""

    def apply(minute: int, value: float) -> float:
        if minute <= start:
            return value
        if minute >= end:
            return value * factor
        return value * (1 + (factor - 1) * (minute - start) / (end - start))

    return apply


def poisson(rng: random.Random, mean: float) -> int:
    """Draw how many events happen in one minute (Poisson distribution, Knuth's method)."""
    if mean <= 0:
        return 0
    limit = math.exp(-mean)
    count = 0
    product = rng.random()
    while product > limit:
        count += 1
        product *= rng.random()
    return count


@dataclass
class Ctx:
    """Everything a scenario can touch while its window is being built."""

    rng: random.Random
    start: datetime
    logs: list[LogRow] = field(default_factory=list)
    deployments: list[DeployRow] = field(default_factory=list)
    effects: dict[tuple[str, str], list[Effect]] = field(default_factory=dict)

    def at(self, minute: float) -> datetime:
        return self.start + timedelta(minutes=minute)

    def log(
        self,
        minute: int,
        service: str,
        level: str,
        message: str,
        second: int | None = None,
        **attributes: object,
    ) -> None:
        """Add one log line at a random second of `minute` (or at `second` if given)."""
        offset = self.rng.randrange(60) if second is None else second
        attrs: dict[str, object] = {
            "host": f"{service}-{self.rng.randrange(1, 5)}",
            "trace_id": f"{self.rng.getrandbits(48):012x}",
        }
        attrs.update(attributes)
        ts = self.at(minute) + timedelta(seconds=offset)
        self.logs.append(LogRow(ts, service, level, message, attrs))

    def deploy(self, minute: int, service: str, version: str, summary: str) -> None:
        """Record a deployment and the start-up log line the new version writes."""
        self.deployments.append(DeployRow(self.at(minute), service, version, summary))
        self.log(minute, service, "INFO", f"service started version {version}", second=20)

    def effect(self, service: str, metric: str, fn: Effect) -> None:
        self.effects.setdefault((service, metric), []).append(fn)

    def repeat(self, start: int, end: int, rate: Rate, emit: Callable[[int], None]) -> None:
        """Call `emit(minute)` a random number of times each minute from `start` up to `end`."""
        for minute in range(start, end):
            per_minute = rate(minute) if callable(rate) else rate
            for _ in range(poisson(self.rng, per_minute)):
                emit(minute)
