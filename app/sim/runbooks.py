"""Runbooks the agents can search when drafting remediation plans.

Six describe how to handle a class of failure. Two are general documents that are not relevant
to any scenario, so retrieval has to pick the right document instead of returning everything.
"""

from __future__ import annotations

from app.sim.types import RunbookRow


def _doc(symptoms: str, diagnosis: str, remediation: str) -> str:
    return f"Symptoms: {symptoms}\n\nDiagnosis: {diagnosis}\n\nRemediation: {remediation}"


RUNBOOKS = (
    RunbookRow(
        title="Database connection pool exhaustion",
        content=_doc(
            symptoms=(
                "Requests fail or time out while waiting for a database connection. Pool "
                "utilization approaches 100%, active connections stay at the pool maximum, and "
                "error rate and latency rise together. Logs mention timeouts acquiring a "
                "connection from the pool."
            ),
            diagnosis=(
                "Check the db_connections metric for the service and compare it with the pool "
                "size. Look for connection leak warnings that name the code path holding "
                "connections. Check whether the service was deployed shortly before connections "
                "started to climb. A steady climb that never falls back points to a leak rather "
                "than a traffic spike."
            ),
            remediation=(
                "If a recent deploy correlates with the climb, roll back to the previous version, "
                "then restart the pods to release the leaked connections. Raising the pool size "
                "only delays the failure. Fix the leaking code path (connections not closed after "
                "use) before redeploying."
            ),
        ),
    ),
    RunbookRow(
        title="Service restarting due to out-of-memory (OOMKilled)",
        content=_doc(
            symptoms=(
                "A service restarts repeatedly with exit code 137. Memory climbs steadily until "
                "the container limit and drops after each restart, forming a sawtooth. Logs show "
                "OutOfMemoryError or heap usage warnings, and requests fail briefly at every "
                "restart."
            ),
            diagnosis=(
                "Plot memory_mb over several hours. Steady growth that starts at a particular "
                "time suggests a leak introduced by a deploy at that time. Look for unbounded "
                "in-memory queues, caches without eviction, or listeners that are never removed. "
                "Compare the restart times with the deploy history."
            ),
            remediation=(
                "Roll back to the last version before memory started growing. As a stopgap, "
                "raise the memory limit to stop the restart loop. Put a maximum size on queues "
                "and caches, and add a heap usage alert, before redeploying."
            ),
        ),
    ),
    RunbookRow(
        title="Rolling back a bad deployment",
        content=_doc(
            symptoms=(
                "The error rate jumps within minutes of a deploy while latency, CPU and memory "
                "stay normal. The same exception repeats in the logs, usually in code touched by "
                "the release, and often only for a subset of requests such as one payment method "
                "or one endpoint."
            ),
            diagnosis=(
                "List the deploys for the service in the hour before the error rate changed. "
                "Confirm that the first errors match the deploy time to the minute. Read the "
                "stack trace to find the changed code path. Check that no other service was "
                "deployed in the same window."
            ),
            remediation=(
                "Roll back to the previous version first and investigate afterwards. Confirm the "
                "error rate returns to normal. Add a test for the failing case before shipping "
                "the fix again."
            ),
        ),
    ),
    RunbookRow(
        title="Cascading timeouts from a slow dependency",
        content=_doc(
            symptoms=(
                "Gateway or front-end services report timeouts and 504 errors while the services "
                "they call look healthy or only mildly slow. Errors are highest at the edge of "
                "the system. One downstream service shows a large latency increase but few "
                "errors of its own."
            ),
            diagnosis=(
                "Walk the request path downstream from the alerting service and compare latency "
                "at each hop. The root cause is the deepest service whose latency rose first. "
                "Look for slow query warnings, sequential scans and recent schema migrations on "
                "that service. Check whether an index was dropped or a query plan changed."
            ),
            remediation=(
                "Fix the slow dependency: recreate the missing index or roll back the migration. "
                "Add timeouts and a circuit breaker so callers fail fast instead of piling up. "
                "Consider shedding load while the dependency recovers."
            ),
        ),
    ),
    RunbookRow(
        title="TLS certificate expired or about to expire",
        content=_doc(
            symptoms=(
                "Calls to a service suddenly fail with TLS handshake errors that mention an "
                "expired certificate. Callers across many services fail at the same moment, no "
                "deploy preceded it, and the affected service's own request rate drops towards "
                "zero because clients never complete the handshake."
            ),
            diagnosis=(
                "Read the error text for x509 expiry messages and note the certificate name and "
                "expiry time. Check the certificate renewal job for earlier failures and for "
                "warnings about the upcoming expiry. Confirm that the failures started at the "
                "expiry time."
            ),
            remediation=(
                "Issue or renew the certificate and reload the service. Fix the renewal "
                "automation. Add expiry alerts that fire weeks before the date, not minutes."
            ),
        ),
    ),
    RunbookRow(
        title="Traffic surge and autoscaling limits",
        content=_doc(
            symptoms=(
                "Request rate at the edge jumps far above normal, CPU saturates, latency climbs "
                "and the service starts rejecting requests with 503 or 429. Worker pools are "
                "saturated and request queues are full. Autoscaling may be pinned at its "
                "maximum."
            ),
            diagnosis=(
                "Compare request_rate_rps with the usual level. Check the access logs for top "
                "talkers by client address or endpoint. Look for autoscaler messages about a "
                "replica cap. Rule out a deploy by checking the deployment history."
            ),
            remediation=(
                "Block or rate limit the offending client at the edge. Raise the autoscaling "
                "maximum and scale out to absorb legitimate load. Add per-client rate limits so "
                "that one client cannot consume all the capacity."
            ),
        ),
    ),
    RunbookRow(
        title="Incident severity definitions",
        content=(
            "Sev1: customer-facing outage or failing payments; page the on-call engineer and the "
            "incident commander immediately.\n"
            "Sev2: major feature degraded for many customers; page the on-call engineer.\n"
            "Sev3: minor degradation or a single non-critical service affected; handle during "
            "working hours.\n"
            "Severity can be raised or lowered as more is learned. Record the reason for any "
            "change in the incident timeline."
        ),
    ),
    RunbookRow(
        title="On-call handoff checklist",
        content=(
            "Before handing over the pager: list open incidents and their current status, note "
            "any alerts that were silenced and why, link the dashboards used during the shift, "
            "record follow-up tasks with owners, and confirm the next on-call engineer has "
            "acknowledged the handoff in the team channel."
        ),
    ),
)
