"""Plain data types shared by the simulator."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from typing import TYPE_CHECKING
from uuid import UUID

if TYPE_CHECKING:
    from app.sim.toolkit import Ctx


@dataclass(frozen=True)
class Service:
    name: str
    tier: str
    owner_team: str
    base_rps: float
    base_latency_ms: float
    base_cpu_pct: float
    base_mem_mb: float
    base_db_conns: float | None = None  # None means the service has no database


@dataclass
class LogRow:
    ts: datetime
    service: str
    level: str
    message: str
    attributes: dict = field(default_factory=dict)


@dataclass(frozen=True)
class MetricRow:
    ts: datetime
    service: str
    metric: str
    value: float


@dataclass(frozen=True)
class DeployRow:
    ts: datetime
    service: str
    version: str
    summary: str


@dataclass(frozen=True)
class IncidentRow:
    id: UUID
    title: str
    description: str
    severity: str
    window_start: datetime
    window_end: datetime
    created_at: datetime


@dataclass(frozen=True)
class RunbookRow:
    title: str
    content: str


@dataclass(frozen=True)
class Scenario:
    """A failure to inject, plus the ground truth used later to score the agents."""

    id: str
    category: str
    culprit_service: str
    root_cause: str
    expected_actions: tuple[str, ...]
    runbook_title: str
    onset_minute: int
    alert_minute: int
    window: tuple[int, int]
    alert_service: str
    alert_title: str
    alert_description: str
    severity: str
    build: Callable[[Ctx], None]
    bad_version: str | None = None
    previous_version: str | None = None
