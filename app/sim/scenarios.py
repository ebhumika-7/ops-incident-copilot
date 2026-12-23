"""The failure scenarios: how each one alters the logs, metrics and deploys, plus ground truth.

Each `_build_*` function injects one failure into a baseline scenario window. The Scenario
objects at the bottom hold the ground truth (root cause, expected fix) that stays out of the
database and is used later to score the agents.
"""

from __future__ import annotations

from datetime import timedelta

from app.sim.toolkit import SPAN_MINUTES, Ctx, ramp, scale
from app.sim.types import Scenario

END = SPAN_MINUTES
TIME_FORMAT = "%Y-%m-%dT%H:%M:%SZ"
SURGE_CLIENT = "203.0.113.45"


def _build_checkout_connection_leak(ctx: Ctx) -> None:
    rng = ctx.rng
    ctx.deploy(62, "checkout-service", "v2.14.0", "Refactor order persistence; batch item inserts")
    ctx.deploy(80, "notification-service", "v1.9.1", "Speed up email template rendering")

    # Leaked connections pile up after the deploy until the pool of 100 is full at minute 98.
    ctx.effect("checkout-service", "db_connections", ramp(62, 98, 100))
    ctx.effect("checkout-service", "latency_p95_ms", ramp(90, 104, 9500))
    ctx.effect("checkout-service", "error_rate_pct", ramp(97, 104, 14))
    ctx.effect("api-gateway", "latency_p95_ms", ramp(95, 106, 2400))
    ctx.effect("api-gateway", "error_rate_pct", ramp(99, 106, 6.5))

    def leak_warning(minute: int) -> None:
        conn = f"conn-{rng.randint(100, 999)}"
        held = rng.randint(300, 1500)
        where = "com.shop.checkout.OrderRepository.saveOrder(OrderRepository.java:118)"
        ctx.log(
            minute,
            "checkout-service",
            "WARN",
            f"Connection leak detection triggered: {conn} held for {held}s, acquired at {where}",
        )

    def pool_utilization(minute: int) -> None:
        active = min(100, int(22 + (minute - 62) * 78 / 36))
        ctx.log(
            minute,
            "checkout-service",
            "WARN",
            f"connection pool utilization at {active}% (active={active}/100, waiting=0)",
        )

    def pool_timeout(minute: int) -> None:
        waiting = rng.randint(10, 80)
        ctx.log(
            minute,
            "checkout-service",
            "ERROR",
            "timeout acquiring connection from pool after 30000ms "
            f"(pool size=100, active=100, waiting={waiting})",
        )

    def pool_unavailable(minute: int) -> None:
        ctx.log(
            minute,
            "checkout-service",
            "ERROR",
            "HikariPool-1 - Connection is not available, request timed out after 30000ms",
        )

    def order_failed(minute: int) -> None:
        order = f"ORD-{rng.randint(100_000, 999_999)}"
        ctx.log(
            minute,
            "checkout-service",
            "ERROR",
            f"order {order} failed: unable to acquire JDBC connection",
        )

    def gateway_503(minute: int) -> None:
        ms = rng.randint(30_000, 31_000)
        ctx.log(
            minute,
            "api-gateway",
            "ERROR",
            f"upstream checkout-service returned 503 for POST /api/v1/checkout ({ms}ms)",
        )

    def gateway_timeout(minute: int) -> None:
        ctx.log(
            minute,
            "api-gateway",
            "ERROR",
            "upstream request timed out after 10000ms (checkout-service)",
        )

    ctx.repeat(70, 98, 0.6, leak_warning)
    ctx.repeat(72, 98, 0.4, pool_utilization)
    ctx.repeat(98, END, 4.0, pool_timeout)
    ctx.repeat(98, END, 2.5, pool_unavailable)
    ctx.repeat(99, END, 2.5, order_failed)
    ctx.repeat(100, END, 4.0, gateway_503)
    ctx.repeat(100, END, 2.5, gateway_timeout)


NOTIFICATION_DEPLOY = 25
NOTIFICATION_RESTARTS = (75, 121, 167)
MEMORY_LIMIT_MB = 1024
MEMORY_AFTER_RESTART_MB = 380


def _notification_memory_fraction(minute: int) -> float:
    """0 right after a (re)start, 1 when the memory limit is hit and the container is killed."""
    if minute < NOTIFICATION_DEPLOY:
        return 0.0
    started = [r for r in NOTIFICATION_RESTARTS if r <= minute]
    upcoming = [r for r in NOTIFICATION_RESTARTS if r > minute]
    begin = started[-1] if started else NOTIFICATION_DEPLOY
    finish = upcoming[0] if upcoming else begin + 46
    return (minute - begin) / (finish - begin)


def _notification_memory_mb(minute: int, normal: float) -> float:
    fraction = _notification_memory_fraction(minute)
    floor = MEMORY_AFTER_RESTART_MB if minute >= NOTIFICATION_RESTARTS[0] else normal
    return floor + (MEMORY_LIMIT_MB - floor) * fraction


def _build_notification_memory_leak(ctx: Ctx) -> None:
    rng = ctx.rng
    ctx.deploy(NOTIFICATION_DEPLOY, "notification-service", "v1.9.2", "Add retry queue for emails")
    ctx.deploy(50, "payments-service", "v3.6.4", "Update dependency versions")

    def memory(minute: int, value: float) -> float:
        if minute < NOTIFICATION_DEPLOY:
            return value
        return _notification_memory_mb(minute, value)

    def restart_window(minute: int) -> bool:
        return any(r <= minute <= r + 1 for r in NOTIFICATION_RESTARTS)

    ctx.effect("notification-service", "memory_mb", memory)
    ctx.effect(
        "notification-service",
        "cpu_pct",
        lambda minute, value: value + 40 * _notification_memory_fraction(minute) ** 3,
    )
    ctx.effect(
        "notification-service",
        "latency_p95_ms",
        lambda minute, value: value * (1 + 2 * _notification_memory_fraction(minute) ** 3),
    )
    ctx.effect(
        "notification-service",
        "error_rate_pct",
        lambda minute, value: 30.0 if restart_window(minute) else value,
    )
    ctx.effect(
        "notification-service",
        "request_rate_rps",
        lambda minute, value: value * 0.1 if restart_window(minute) else value,
    )

    def queue_warning(minute: int) -> None:
        size = int(_notification_memory_fraction(minute) * 180_000) + rng.randint(0, 2_000)
        ctx.log(
            minute,
            "notification-service",
            "WARN",
            f"retry queue size={size} (no maximum configured)",
        )

    def heap_warning(minute: int) -> None:
        used = int(_notification_memory_mb(minute, 600))
        pct = int(100 * used / MEMORY_LIMIT_MB)
        ctx.log(
            minute,
            "notification-service",
            "WARN",
            f"heap usage at {pct}% (used={used}MB of {MEMORY_LIMIT_MB}MB), GC overhead increasing",
        )

    def heap_rate(minute: int) -> float:
        return 0.35 if _notification_memory_fraction(minute) > 0.6 else 0.0

    ctx.repeat(35, END, 0.5, queue_warning)
    ctx.repeat(NOTIFICATION_DEPLOY, END, heap_rate, heap_warning)

    for count, restart in enumerate(NOTIFICATION_RESTARTS, start=1):
        order = f"ORD-{rng.randint(100_000, 999_999)}"
        ctx.log(
            restart,
            "notification-service",
            "ERROR",
            "java.lang.OutOfMemoryError: Java heap space",
            second=5,
        )
        ctx.log(
            restart,
            "notification-service",
            "ERROR",
            f"container terminated: OOMKilled (exit code 137), restart count={count}",
            second=7,
        )
        ctx.log(
            restart,
            "notification-service",
            "INFO",
            "service started version v1.9.2",
            second=41,
        )
        ctx.log(
            restart,
            "checkout-service",
            "WARN",
            f"notification-service unavailable, queued event for retry (order {order})",
            second=15,
        )


def _build_payments_bad_deploy(ctx: Ctx) -> None:
    rng = ctx.rng
    ctx.deploy(100, "payments-service", "v3.7.0", "Add wallet payment method; refactor mapping")
    ctx.deploy(85, "auth-service", "v5.2.1", "Bump logging library")

    ctx.effect("payments-service", "error_rate_pct", ramp(100, 102, 31))
    ctx.effect("checkout-service", "error_rate_pct", ramp(100, 103, 22))
    ctx.effect("api-gateway", "error_rate_pct", ramp(100, 104, 9))

    def null_pointer(minute: int) -> None:
        ctx.log(
            minute,
            "payments-service",
            "ERROR",
            'NullPointerException: Cannot invoke "PaymentMethod.getType()" because "method" is '
            "null at com.shop.payments.PaymentMethodMapper.map(PaymentMethodMapper.java:57)",
            payment_method="wallet",
        )

    def authorization_failed(minute: int) -> None:
        payment = f"PAY-{rng.randint(100_000, 999_999)}"
        ctx.log(
            minute,
            "payments-service",
            "ERROR",
            f"payment {payment} authorization failed: internal error (method=wallet)",
            payment_method="wallet",
        )

    def checkout_failed(minute: int) -> None:
        order = f"ORD-{rng.randint(100_000, 999_999)}"
        ctx.log(
            minute,
            "checkout-service",
            "ERROR",
            f"payment authorization failed for order {order}: payments-service returned 500",
        )

    def gateway_502(minute: int) -> None:
        ms = rng.randint(120, 400)
        ctx.log(
            minute,
            "api-gateway",
            "ERROR",
            f"POST /api/v1/checkout 502 {ms}ms (upstream error from checkout-service)",
        )

    ctx.repeat(101, END, 4.0, null_pointer)
    ctx.repeat(101, END, 3.0, authorization_failed)
    ctx.repeat(101, END, 5.0, checkout_failed)
    ctx.repeat(102, END, 3.0, gateway_502)


def _build_inventory_missing_index(ctx: Ctx) -> None:
    rng = ctx.rng
    ctx.deploy(90, "inventory-service", "v4.2.0", "Add sku attributes table (migration 0042)")
    ctx.deploy(78, "auth-service", "v5.2.0", "Rotate JWT signing keys")
    ctx.log(
        90,
        "inventory-service",
        "INFO",
        "migration 0042_add_sku_attributes applied: CREATE TABLE sku_attributes; "
        "DROP INDEX idx_stock_sku",
        second=12,
    )

    ctx.effect("inventory-service", "latency_p95_ms", ramp(91, 100, 6500))
    ctx.effect("inventory-service", "cpu_pct", ramp(91, 104, 72))
    ctx.effect("inventory-service", "db_connections", ramp(92, 105, 55))
    ctx.effect("checkout-service", "latency_p95_ms", ramp(95, 106, 7800))
    ctx.effect("checkout-service", "error_rate_pct", ramp(100, 108, 18))
    ctx.effect("api-gateway", "latency_p95_ms", ramp(98, 110, 9800))
    ctx.effect("api-gateway", "error_rate_pct", ramp(102, 110, 12))

    def slow_query(minute: int) -> None:
        ms = rng.randint(3000, 9000)
        ctx.log(
            minute,
            "inventory-service",
            "WARN",
            f"slow query detected ({ms}ms): SELECT qty FROM stock WHERE sku = $1 "
            "-- Seq Scan on stock (rows=2400000)",
        )

    def statement_timeout(minute: int) -> None:
        ctx.log(
            minute,
            "inventory-service",
            "ERROR",
            "statement timeout after 8000ms: SELECT qty FROM stock WHERE sku = $1",
        )

    def inventory_timeout(minute: int) -> None:
        order = f"ORD-{rng.randint(100_000, 999_999)}"
        ctx.log(
            minute,
            "checkout-service",
            "ERROR",
            f"inventory-service call timed out after 5000ms (reserve stock for order {order})",
        )

    def inventory_retry(minute: int) -> None:
        ctx.log(
            minute,
            "checkout-service",
            "WARN",
            "retrying inventory-service call (attempt 2/3)",
        )

    def gateway_504(minute: int) -> None:
        ms = rng.randint(10_000, 10_150)
        ctx.log(
            minute,
            "api-gateway",
            "ERROR",
            f"504 Gateway Timeout POST /api/v1/checkout {ms}ms",
        )

    def gateway_upstream_timeout(minute: int) -> None:
        ctx.log(
            minute,
            "api-gateway",
            "ERROR",
            "upstream request timed out after 10000ms (checkout-service)",
        )

    ctx.repeat(92, END, 3.0, slow_query)
    ctx.repeat(96, END, 0.5, statement_timeout)
    ctx.repeat(100, END, 5.0, inventory_timeout)
    ctx.repeat(100, END, 4.0, inventory_retry)
    ctx.repeat(102, END, 3.5, gateway_504)
    ctx.repeat(102, END, 3.0, gateway_upstream_timeout)


def _build_auth_certificate_expiry(ctx: Ctx) -> None:
    rng = ctx.rng
    expiry_minute = 110
    expiry = ctx.at(expiry_minute).strftime(TIME_FORMAT)
    ctx.deploy(92, "checkout-service", "v2.13.3", "Hotfix: correct tax rounding")

    ctx.log(
        52,
        "auth-service",
        "WARN",
        "certificate renewal job failed: ACME challenge timed out for auth.internal.shop; "
        "will retry in 24h",
        second=30,
    )
    ctx.log(
        100,
        "auth-service",
        "WARN",
        "TLS certificate for auth.internal.shop expires in 10 minutes",
        second=0,
    )

    ctx.effect("auth-service", "request_rate_rps", scale(109, 111, 0.03))
    ctx.effect("api-gateway", "error_rate_pct", ramp(110, 112, 40))
    ctx.effect("checkout-service", "error_rate_pct", ramp(110, 113, 33))
    ctx.effect("payments-service", "error_rate_pct", ramp(110, 113, 30))

    def handshake_error(minute: int, service: str, prefix: str) -> None:
        offset = rng.randrange(60)
        now = (ctx.at(minute) + timedelta(seconds=offset)).strftime(TIME_FORMAT)
        ctx.log(
            minute,
            service,
            "ERROR",
            f"{prefix}x509: certificate has expired or is not yet valid: "
            f"current time {now} is after {expiry}",
            second=offset,
        )

    def gateway_handshake(minute: int) -> None:
        handshake_error(
            minute,
            "api-gateway",
            "auth token validation failed: TLS handshake error calling auth-service: ",
        )

    def checkout_handshake(minute: int) -> None:
        handshake_error(
            minute,
            "checkout-service",
            "failed to call auth-service: remote error: tls: bad certificate (",
        )

    def payments_handshake(minute: int) -> None:
        handshake_error(
            minute,
            "payments-service",
            "service token request to auth-service failed: TLS handshake error: ",
        )

    def gateway_503(minute: int) -> None:
        ctx.log(
            minute,
            "api-gateway",
            "WARN",
            "returning 503 for authenticated request: auth-service unavailable",
        )

    def serving_expired(minute: int) -> None:
        ago = minute - expiry_minute
        ctx.log(
            minute,
            "auth-service",
            "WARN",
            f"serving expired TLS certificate CN=auth.internal.shop (expired {ago} minutes ago)",
        )

    ctx.repeat(expiry_minute, END, 8.0, gateway_handshake)
    ctx.repeat(expiry_minute, END, 4.0, checkout_handshake)
    ctx.repeat(expiry_minute, END, 3.0, payments_handshake)
    ctx.repeat(expiry_minute, END, 6.0, gateway_503)
    ctx.repeat(expiry_minute, END, 0.25, serving_expired)


def _build_gateway_traffic_surge(ctx: Ctx) -> None:
    rng = ctx.rng
    ctx.deploy(96, "auth-service", "v5.2.2", "Tune token cache TTL")

    ctx.effect("api-gateway", "request_rate_rps", ramp(100, 106, 650))
    ctx.effect("api-gateway", "cpu_pct", ramp(100, 108, 96))
    ctx.effect("api-gateway", "latency_p95_ms", ramp(101, 110, 2600))
    ctx.effect("api-gateway", "error_rate_pct", ramp(103, 110, 9))
    ctx.effect("inventory-service", "request_rate_rps", scale(100, 108, 2.2))
    ctx.effect("inventory-service", "latency_p95_ms", scale(102, 110, 1.8))

    def search_flood(minute: int) -> None:
        term = rng.choice(("shoes", "laptop", "phone", "jacket", "watch", "camera"))
        ms = rng.randint(400, 1800)
        ctx.log(
            minute,
            "api-gateway",
            "INFO",
            f"GET /api/v1/search?q={term} 200 {ms}ms client={SURGE_CLIENT}",
            client_ip=SURGE_CLIENT,
        )

    def pool_saturated(minute: int) -> None:
        queued = rng.randint(80, 500)
        ctx.log(
            minute,
            "api-gateway",
            "WARN",
            f"worker pool saturated (active=64/64, queued={queued})",
        )

    def autoscaler_capped(minute: int) -> None:
        ctx.log(
            minute,
            "api-gateway",
            "WARN",
            "autoscaler: desired replicas 12 exceeds maximum 6, staying at 6 replicas",
        )

    def queue_full(minute: int) -> None:
        ctx.log(
            minute,
            "api-gateway",
            "ERROR",
            "request queue full, rejecting request with 503 (queued=512)",
        )

    ctx.repeat(100, END, 14.0, search_flood)
    ctx.repeat(100, END, 5.0, pool_saturated)
    ctx.repeat(101, END, 0.5, autoscaler_capped)
    ctx.repeat(104, END, 6.0, queue_full)


SCENARIOS = (
    Scenario(
        id="checkout-connection-leak",
        category="resource_exhaustion",
        culprit_service="checkout-service",
        root_cause=(
            "checkout-service v2.14.0 introduced a database connection leak in "
            "OrderRepository.saveOrder. Leaked connections filled the pool of 100 and new "
            "requests timed out waiting for a connection."
        ),
        expected_actions=(
            "Roll back checkout-service to v2.13.2",
            "Restart the checkout-service pods to release the leaked connections",
            "Fix the connection leak in OrderRepository.saveOrder before redeploying",
        ),
        runbook_title="Database connection pool exhaustion",
        onset_minute=98,
        alert_minute=106,
        window=(48, 128),
        alert_service="checkout-service",
        alert_title="checkout-service: elevated error rate and latency",
        alert_description=(
            "Error rate above 5% for 5 minutes and p95 latency above 5s on checkout-service. "
            "Customers report failed checkouts."
        ),
        severity="sev2",
        build=_build_checkout_connection_leak,
        bad_version="v2.14.0",
        previous_version="v2.13.2",
    ),
    Scenario(
        id="notification-memory-leak",
        category="resource_exhaustion",
        culprit_service="notification-service",
        root_cause=(
            "notification-service v1.9.2 added an in-memory retry queue with no maximum size. "
            "The queue grows without bound, heap usage reaches the 1024MB limit and the "
            "container is OOMKilled, then the cycle repeats after each restart."
        ),
        expected_actions=(
            "Roll back notification-service to v1.9.1",
            "Raise the memory limit temporarily to stop the restart loop",
            "Put a maximum size on the retry queue before redeploying",
        ),
        runbook_title="Service restarting due to out-of-memory (OOMKilled)",
        onset_minute=75,
        alert_minute=123,
        window=(15, 133),
        alert_service="notification-service",
        alert_title="notification-service: pod restarting repeatedly (OOMKilled)",
        alert_description=(
            "notification-service restarted 2 times in the last 50 minutes (exit code 137). "
            "Email delivery is delayed."
        ),
        severity="sev3",
        build=_build_notification_memory_leak,
        bad_version="v1.9.2",
        previous_version="v1.9.1",
    ),
    Scenario(
        id="payments-bad-deploy",
        category="bad_deploy",
        culprit_service="payments-service",
        root_cause=(
            "payments-service v3.7.0 added the wallet payment method but the mapper throws a "
            "NullPointerException for it (PaymentMethodMapper.map), so every wallet payment "
            "fails with a 500."
        ),
        expected_actions=(
            "Roll back payments-service to v3.6.4",
            "Add a null check for the payment method in PaymentMethodMapper before redeploying",
            "Add a regression test covering wallet payments",
        ),
        runbook_title="Rolling back a bad deployment",
        onset_minute=101,
        alert_minute=108,
        window=(80, 135),
        alert_service="payments-service",
        alert_title="payments-service: payment failures spiking",
        alert_description=(
            "Payment authorization failure rate above 25% for 5 minutes. Checkout conversion "
            "is dropping."
        ),
        severity="sev1",
        build=_build_payments_bad_deploy,
        bad_version="v3.7.0",
        previous_version="v3.6.4",
    ),
    Scenario(
        id="inventory-missing-index",
        category="dependency_slowdown",
        culprit_service="inventory-service",
        root_cause=(
            "Migration 0042 in inventory-service v4.2.0 dropped the index idx_stock_sku. Stock "
            "lookups became sequential scans taking 3-9 seconds, so checkout-service timed out "
            "waiting for inventory and the gateway returned 504s."
        ),
        expected_actions=(
            "Recreate the dropped index idx_stock_sku on the stock table",
            "Alternatively roll back inventory-service to v4.1.9 and revert migration 0042",
            "Add a timeout and circuit breaker around the inventory call in checkout-service",
        ),
        runbook_title="Cascading timeouts from a slow dependency",
        onset_minute=95,
        alert_minute=110,
        window=(70, 135),
        alert_service="api-gateway",
        alert_title="api-gateway: 504 errors and elevated latency",
        alert_description=(
            "Gateway 5xx rate above 10% for 5 minutes, mostly 504 Gateway Timeout on checkout "
            "endpoints."
        ),
        severity="sev2",
        build=_build_inventory_missing_index,
        bad_version="v4.2.0",
        previous_version="v4.1.9",
    ),
    Scenario(
        id="auth-certificate-expiry",
        category="certificate_expiry",
        culprit_service="auth-service",
        root_cause=(
            "The TLS certificate for auth.internal.shop expired because the automated renewal "
            "job had been failing (ACME challenge timeout). Every service calling auth-service "
            "failed the TLS handshake from the moment of expiry."
        ),
        expected_actions=(
            "Renew the TLS certificate for auth.internal.shop and reload auth-service",
            "Fix the failing certificate renewal job",
            "Add certificate expiry alerts that fire weeks before the date",
        ),
        runbook_title="TLS certificate expired or about to expire",
        onset_minute=110,
        alert_minute=116,
        window=(50, 140),
        alert_service="api-gateway",
        alert_title="api-gateway: authenticated requests failing with 503",
        alert_description=(
            "503 rate above 35% on authenticated endpoints for 5 minutes. Login and checkout "
            "are failing."
        ),
        severity="sev1",
        build=_build_auth_certificate_expiry,
    ),
    Scenario(
        id="gateway-traffic-surge",
        category="traffic_surge",
        culprit_service="api-gateway",
        root_cause=(
            "A single client (203.0.113.45) started sending about five times the normal request "
            "volume to /api/v1/search. api-gateway workers saturated and autoscaling was capped "
            "at its maximum of 6 replicas, so legitimate requests queued and were rejected."
        ),
        expected_actions=(
            "Block or rate limit client 203.0.113.45 at the edge",
            "Raise the autoscaling maximum for api-gateway above 6 replicas and scale out",
            "Add per-client rate limiting to the gateway",
        ),
        runbook_title="Traffic surge and autoscaling limits",
        onset_minute=100,
        alert_minute=108,
        window=(75, 135),
        alert_service="api-gateway",
        alert_title="api-gateway: high latency and 503 errors",
        alert_description=(
            "p95 latency above 2s and 503 rate above 5% on api-gateway for 5 minutes. "
            "CPU is at 95%."
        ),
        severity="sev2",
        build=_build_gateway_traffic_surge,
    ),
)
