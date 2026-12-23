"""A rule-based stand-in for the language model.

It makes the whole system runnable without an API key, and gives the evaluation something to
compare a model with. It uses the same tools and sees the same data. Its keyword rules were
written by someone who knew the scenarios, so its score says nothing about unseen incidents.
"""

import re
from collections import Counter
from datetime import datetime, timedelta

from app.agents.schemas import (
    Brief,
    Diagnosis,
    Finding,
    Findings,
    Incident,
    RemediationPlan,
    RemediationStep,
)
from app.agents.trace import RunContext

LOG_QUERIES = (
    "timeout failure unavailable error",
    "resource limit reached, exhausted, saturated or leaking",
    "expired, slow or rejected",
)
METRICS = ("error_rate_pct", "latency_p95_ms", "cpu_pct", "memory_mb", "db_connections")
MIN_COUNT = 2  # one-off warnings are normal background noise
CATEGORY_RULES = (
    ("certificate_expiry", r"x509|certificate"),
    ("resource_exhaustion", r"OutOfMemory|OOMKilled|heap usage|connection pool|connection leak"),
    ("dependency_slowdown", r"slow query|statement timeout"),
    ("traffic_surge", r"autoscaler|queue full|worker pool saturated"),
    ("bad_deploy", r"Exception|internal error"),
)
DEPLOY_TO_SYMPTOM = timedelta(minutes=60)
DEPLOYED = "deployed "


class BaselineBrain:
    name = "baseline"

    async def plan_investigation(
        self, ctx: RunContext, incident: Incident, previous: Diagnosis | None
    ) -> Brief:
        return Brief(
            log_focus=f"{incident.title}. {incident.description or ''}".strip(),
            metrics_focus="All services, all metrics, and deploys in the window",
        )

    async def analyze_logs(self, ctx: RunContext, incident: Incident, focus: str) -> Findings:
        groups = {}
        for query in (focus[:500], *LOG_QUERIES):
            args = {"query": query, "levels": ["WARN", "ERROR"], "limit": 20}
            for group in await ctx.call_tool("log_analyst", "search_logs", args):
                groups[group["service"], group["message"]] = group
        kept = sorted(
            (g for g in groups.values() if g["count"] >= MIN_COUNT), key=lambda g: -g["count"]
        )
        return Findings(
            summary=f"{len(kept)} recurring warning or error patterns",
            findings=[
                Finding(
                    service=g["service"],
                    statement=f"{g['level']} x{g['count']}: {g['message']}",
                    started_at=g["first_seen"],
                )
                for g in kept
            ],
        )

    async def analyze_metrics(self, ctx: RunContext, incident: Incident, focus: str) -> Findings:
        findings = []
        for metric in METRICS:
            for row in await ctx.call_tool("metrics_analyst", "query_metrics", {"metric": metric}):
                if row["sustained_change_since"]:
                    findings.append(
                        Finding(
                            service=row["service"],
                            statement=f"{metric} moved from {row['baseline']} to {row['last']} "
                            f"(max {row['max']})",
                            started_at=row["sustained_change_since"],
                        )
                    )
        changed = len(findings)
        for deploy in await ctx.call_tool("metrics_analyst", "recent_deploys", {}):
            findings.append(
                Finding(
                    service=deploy["service"],
                    statement=f"{DEPLOYED}{deploy['version']}: {deploy['summary']}",
                    started_at=deploy["ts"],
                )
            )
        return Findings(summary=f"{changed} sustained metric changes", findings=findings)

    async def diagnose(
        self, ctx: RunContext, incident: Incident, logs: Findings, metrics: Findings
    ) -> Diagnosis:
        deploys = [f for f in metrics.findings if f.statement.startswith(DEPLOYED)]
        changes = [f for f in metrics.findings if not f.statement.startswith(DEPLOYED)]
        services = {f.service for f in [*logs.findings, *metrics.findings]}
        # A log line that names another service blames that service, not the one that wrote it.
        scores: Counter[str] = Counter({service: 0 for service in services})
        own_logs: dict[str, list[Finding]] = {service: [] for service in services}
        for finding in logs.findings:
            named = {s for s in services if s != finding.service and s in finding.statement}
            for service in named:
                scores[service] += 1
            if not named:
                scores[finding.service] += 1
                own_logs[finding.service].append(finding)
        scores.update(f.service for f in changes)

        suspects: dict[str, Finding] = {}
        for deploy in deploys:
            symptoms = [
                f.started_at
                for f in [*own_logs[deploy.service], *changes]
                if f.service == deploy.service and f.started_at >= deploy.started_at
            ]
            if symptoms and min(symptoms) - deploy.started_at <= DEPLOY_TO_SYMPTOM:
                suspects[deploy.service] = deploy
                scores[deploy.service] += 2

        if not scores:
            return Diagnosis(
                root_cause="No recurring errors, metric changes or deploys were found.",
                culprit_service=incident.title.partition(":")[0],
                category="other",
                confidence=0.1,
                evidence=[],
                open_questions=["What did the alert measure?"],
            )
        culprit, score = max(scores.items(), key=lambda item: (item[1], item[0]))
        evidence = [
            f
            for f in [*own_logs[culprit], *logs.findings, *changes]
            if f.service == culprit or culprit in f.statement
        ]
        text = "\n".join(f.statement for f in evidence)
        category = next((c for c, rule in CATEGORY_RULES if re.search(rule, text)), "other")
        deploy = suspects.get(culprit)
        version = deploy.statement.removeprefix(DEPLOYED).partition(":")[0] if deploy else None
        lines = list(dict.fromkeys(f.statement for f in evidence))[:6]
        started: list[datetime] = [f.started_at for f in evidence if f.started_at]
        return Diagnosis(
            root_cause=f"{category.replace('_', ' ')} in {culprit}"
            + (f" after {deploy.statement}" if deploy else "")
            + (f", first seen {min(started):%H:%M} UTC" if started else "")
            + (f". Main signal: {lines[0]}" if lines else ""),
            culprit_service=culprit,
            category=category,
            suspect_version=version,
            confidence=round(min(0.9, score / sum(scores.values()) + 0.2), 2),
            evidence=lines,
        )

    async def plan_remediation(
        self, ctx: RunContext, incident: Incident, diagnosis: Diagnosis
    ) -> RemediationPlan:
        query = " ".join([diagnosis.category.replace("_", " "), *diagnosis.evidence])[:500]
        books = await ctx.call_tool("remediation_planner", "search_runbooks", {"query": query})
        service = diagnosis.culprit_service
        steps = []
        if diagnosis.suspect_version:
            action = f"Roll back {service} from {diagnosis.suspect_version} to the previous version"
            steps.append(RemediationStep(action=action, service=service, risk="medium"))
        if books:
            advice = books[0]["content"].partition("Remediation: ")[2]
            for sentence in re.split(r"(?<=\.)\s+", advice.strip()):
                if sentence:
                    steps.append(RemediationStep(action=sentence, service=service, risk="medium"))
        if not steps:
            action = "Escalate to the owning team"
            steps.append(RemediationStep(action=action, service=service, risk="low"))
        return RemediationPlan(
            summary=f"Mitigate {diagnosis.category.replace('_', ' ')} in {service}",
            runbook_title=books[0]["title"] if books else None,
            steps=steps,
            verification="Error rate and latency return to their baseline for 15 minutes.",
        )
