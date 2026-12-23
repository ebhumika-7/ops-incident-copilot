# Demo

Recorded output of `python -m app.demo --decision approved`, using the rule-based baseline (no
language model). The alert is on `api-gateway`; the cause is two services away, in
`inventory-service`, where a migration dropped an index.

```text
INCIDENT  sev2  api-gateway: 504 errors and elevated latency
Gateway 5xx rate above 10% for 5 minutes, mostly 504 Gateway Timeout on checkout endpoints.

AGENT STEPS
    1  supervisor              decision
    2  metrics_analyst         query_metrics
    3  metrics_analyst         query_metrics
    4  metrics_analyst         query_metrics
    5  metrics_analyst         query_metrics
    6  metrics_analyst         query_metrics
    7  metrics_analyst         recent_deploys
    8  log_analyst             search_logs
    9  log_analyst             search_logs
   10  log_analyst             search_logs
   11  log_analyst             search_logs
   12  root_cause_synthesizer  decision
   13  remediation_planner     search_runbooks
   14  remediation_planner     decision

DIAGNOSIS  (by baseline, confidence 0.68)
dependency slowdown in inventory-service after deployed v4.2.0: Add sku attributes table (migration 0042), first seen 10:32 UTC. Main signal: WARN x119: slow query detected (7396ms): SELECT qty FROM stock WHERE sku = $1 -- Seq Scan on stock (rows=2400000)

PLAN  (runbook: Cascading timeouts from a slow dependency)
  1. [medium risk] Roll back inventory-service from v4.2.0 to the previous version
  2. [medium risk] Fix the slow dependency: recreate the missing index or roll back the migration.
  3. [medium risk] Add timeouts and a circuit breaker so callers fail fast instead of piling up.
  4. [medium risk] Consider shedding load while the dependency recovers.

APPROVED  run completed
  DRY RUN, nothing was changed: Roll back inventory-service from v4.2.0 to the previous version
  DRY RUN, nothing was changed: Fix the slow dependency: recreate the missing index or roll back the migration.
  DRY RUN, nothing was changed: Add timeouts and a circuit breaker so callers fail fast instead of piling up.
  DRY RUN, nothing was changed: Consider shedding load while the dependency recovers.
```
