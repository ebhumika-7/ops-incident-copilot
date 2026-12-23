"""Build the synthetic world: services, baseline traffic, failure scenarios and runbooks."""

from __future__ import annotations

import random
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from app.sim.runbooks import RUNBOOKS
from app.sim.scenarios import SCENARIOS
from app.sim.toolkit import SPAN_MINUTES, Ctx
from app.sim.types import (
    DeployRow,
    IncidentRow,
    LogRow,
    MetricRow,
    RunbookRow,
    Scenario,
    Service,
)

# Scenario 0 starts here; each following scenario starts one day later.
ANCHOR = datetime(2026, 3, 2, 9, 0, tzinfo=UTC)

SERVICES = (
    Service("api-gateway", "tier1", "platform", 120, 95, 38, 900),
    Service("auth-service", "tier1", "platform", 60, 45, 30, 700, 10),
    Service("checkout-service", "tier1", "commerce", 40, 180, 42, 1200, 22),
    Service("payments-service", "tier1", "payments", 25, 240, 35, 1000, 16),
    Service("inventory-service", "tier2", "commerce", 55, 70, 33, 800, 20),
    Service("notification-service", "tier3", "engagement", 15, 60, 25, 600),
)

PAYMENT_METHODS = ("card", "bank_transfer", "gift_card")
EMAIL_TEMPLATES = ("order_confirmation", "shipping_update", "password_reset", "promo")

# Everyday log lines. Placeholders are filled with random values by `_fill`.
TEMPLATES = {
    "INFO": {
        "api-gateway": (
            "GET /api/v1/products 200 {ms}ms",
            "GET /api/v1/orders/{oid} 200 {ms}ms",
            "POST /api/v1/cart 201 {ms}ms",
            "POST /api/v1/checkout 200 {ms}ms",
            "health check passed",
        ),
        "auth-service": (
            "token issued for user {uid}",
            "token validated for user {uid} in {ms}ms",
            "session refreshed for user {uid}",
        ),
        "checkout-service": (
            "order {oid} created for user {uid}",
            "cart {cid} validated ({n} items)",
            "payment authorization requested for order {oid}",
            "order {oid} confirmed",
        ),
        "payments-service": (
            "payment {pid} authorized amount={amt} method={method}",
            "payment {pid} captured amount={amt}",
            "refund issued for payment {pid}",
        ),
        "inventory-service": (
            "stock reserved sku={sku} qty={qty}",
            "stock released sku={sku} qty={qty}",
            "inventory sync completed in {ms}ms",
        ),
        "notification-service": (
            "email queued for user {uid} template={tpl}",
            "push notification sent to user {uid}",
            "queue depth {n}",
        ),
    },
    "WARN": {
        "api-gateway": (
            "slow request: GET /api/v1/products took {slow}ms",
            "client disconnected before response was sent",
            "retrying upstream request (attempt 2/3)",
        ),
        "auth-service": (
            "invalid token rejected for user {uid}",
            "login attempt throttled for user {uid}",
        ),
        "checkout-service": (
            "cart {cid} contains an out-of-stock item",
            "retrying payment authorization for order {oid} (attempt 2/3)",
        ),
        "payments-service": (
            "payment {pid} declined: insufficient funds",
            "card verification slow: {slow}ms",
        ),
        "inventory-service": (
            "stock level low for sku={sku} (qty={qty})",
            "cache miss for sku={sku}",
        ),
        "notification-service": (
            "email provider rate limit approaching",
            "template {tpl} rendered slowly ({slow}ms)",
        ),
    },
    "ERROR": {
        "api-gateway": ("unhandled error in request handler: invalid request body",),
        "auth-service": ("failed to verify token signature for user {uid}",),
        "checkout-service": ("order {oid} failed validation: unknown shipping address",),
        "payments-service": ("payment {pid} failed: card network timeout",),
        "inventory-service": ("stock update conflict for sku={sku}, giving up after 3 retries",),
        "notification-service": ("email delivery failed for user {uid}: mailbox unavailable",),
    },
}

LEVELS = ("INFO", "WARN", "ERROR")
LEVEL_WEIGHTS = (970, 27, 3)
LOGS_PER_MINUTE = (0, 1, 2, 3)
LOGS_PER_MINUTE_WEIGHTS = (20, 50, 25, 5)

METRICS = (
    "latency_p95_ms",
    "error_rate_pct",
    "cpu_pct",
    "memory_mb",
    "request_rate_rps",
    "db_connections",
)
METRIC_NOISE = {  # relative standard deviation of the noise added to each metric
    "latency_p95_ms": 0.06,
    "error_rate_pct": 0.25,
    "cpu_pct": 0.05,
    "memory_mb": 0.012,
    "request_rate_rps": 0.08,
    "db_connections": 0.08,
}
CAPPED_AT_100 = {"error_rate_pct", "cpu_pct", "db_connections"}


@dataclass
class World:
    services: tuple[Service, ...]
    logs: list[LogRow]
    metrics: list[MetricRow]
    deployments: list[DeployRow]
    incidents: list[IncidentRow]
    runbooks: tuple[RunbookRow, ...]
    scenarios: tuple[Scenario, ...]


def _fill(rng: random.Random, template: str) -> str:
    values = {
        "uid": rng.randint(10_000, 99_999),
        "oid": f"ORD-{rng.randint(100_000, 999_999)}",
        "cid": f"CART-{rng.randint(100_000, 999_999)}",
        "pid": f"PAY-{rng.randint(100_000, 999_999)}",
        "sku": f"SKU-{rng.randint(1000, 1999)}",
        "qty": rng.randint(1, 4),
        "amt": f"{rng.uniform(5, 250):.2f}",
        "method": rng.choice(PAYMENT_METHODS),
        "tpl": rng.choice(EMAIL_TEMPLATES),
        "ms": rng.randint(8, 240),
        "slow": rng.randint(800, 2500),
        "n": rng.randint(0, 40),
    }
    return template.format(**values)


def _baseline_logs(ctx: Ctx) -> None:
    """Everyday traffic: mostly INFO, with the occasional warning and rare error."""
    rng = ctx.rng
    for minute in range(SPAN_MINUTES):
        for service in SERVICES:
            count = rng.choices(LOGS_PER_MINUTE, weights=LOGS_PER_MINUTE_WEIGHTS)[0]
            for _ in range(count):
                level = rng.choices(LEVELS, weights=LEVEL_WEIGHTS)[0]
                template = rng.choice(TEMPLATES[level][service.name])
                message = _fill(rng, template)
                if service.name == "api-gateway":
                    client_ip = f"198.51.100.{rng.randint(1, 254)}"
                    ctx.log(minute, service.name, level, message, client_ip=client_ip)
                else:
                    ctx.log(minute, service.name, level, message)


def _normal_value(service: Service, metric: str) -> float | None:
    return {
        "latency_p95_ms": service.base_latency_ms,
        "error_rate_pct": 0.25,
        "cpu_pct": service.base_cpu_pct,
        "memory_mb": service.base_mem_mb,
        "request_rate_rps": service.base_rps,
        "db_connections": service.base_db_conns,
    }[metric]


def _metric_rows(ctx: Ctx) -> list[MetricRow]:
    """One value per service and metric each minute: normal level, failure effects, noise."""
    rows = []
    for minute in range(SPAN_MINUTES):
        ts = ctx.at(minute)
        for service in SERVICES:
            for metric in METRICS:
                value = _normal_value(service, metric)
                if value is None:
                    continue
                for effect in ctx.effects.get((service.name, metric), ()):
                    value = effect(minute, value)
                value *= 1 + ctx.rng.gauss(0, METRIC_NOISE[metric])
                value = max(value, 0.0)
                if metric in CAPPED_AT_100:
                    value = min(value, 100.0)
                if metric == "db_connections":
                    value = float(round(value))
                rows.append(MetricRow(ts, service.name, metric, round(value, 2)))
    return rows


def incident_window(index: int, scenario: Scenario) -> tuple[datetime, datetime]:
    """Start and end of the period the incident's alert points at."""
    start = ANCHOR + timedelta(days=index)
    first, last = scenario.window
    return start + timedelta(minutes=first), start + timedelta(minutes=last)


def _incident_row(index: int, scenario: Scenario) -> IncidentRow:
    window_start, window_end = incident_window(index, scenario)
    return IncidentRow(
        id=uuid.uuid5(uuid.NAMESPACE_URL, f"ops-incident-copilot/{scenario.id}"),
        title=scenario.alert_title,
        description=scenario.alert_description,
        severity=scenario.severity,
        window_start=window_start,
        window_end=window_end,
        created_at=ANCHOR + timedelta(days=index, minutes=scenario.alert_minute),
    )


def build_world(seed: int = 42) -> World:
    """Generate all data in memory. The same seed always gives the same world."""
    logs: list[LogRow] = []
    metrics: list[MetricRow] = []
    deployments: list[DeployRow] = []
    incidents: list[IncidentRow] = []

    for index, scenario in enumerate(SCENARIOS):
        start = ANCHOR + timedelta(days=index)
        ctx = Ctx(rng=random.Random(f"{seed}:{scenario.id}"), start=start)
        _baseline_logs(ctx)
        scenario.build(ctx)
        metrics.extend(_metric_rows(ctx))
        logs.extend(ctx.logs)
        deployments.extend(ctx.deployments)
        incidents.append(_incident_row(index, scenario))

    logs.sort(key=lambda row: (row.ts, row.service, row.level, row.message))
    deployments.sort(key=lambda row: (row.ts, row.service))
    return World(SERVICES, logs, metrics, deployments, incidents, RUNBOOKS, SCENARIOS)
