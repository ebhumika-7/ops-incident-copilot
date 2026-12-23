"""The interface the graph uses to think. `LLMBrain` uses a language model; `BaselineBrain`
uses fixed rules and needs no API key."""

from typing import Protocol

from app.agents.schemas import Brief, Diagnosis, Findings, Incident, RemediationPlan
from app.agents.trace import RunContext


class Brain(Protocol):
    name: str  # stored with each run, so results can be traced to what produced them

    async def plan_investigation(
        self, ctx: RunContext, incident: Incident, previous: Diagnosis | None
    ) -> Brief: ...

    async def analyze_logs(self, ctx: RunContext, incident: Incident, focus: str) -> Findings: ...

    async def analyze_metrics(
        self, ctx: RunContext, incident: Incident, focus: str
    ) -> Findings: ...

    async def diagnose(
        self, ctx: RunContext, incident: Incident, logs: Findings, metrics: Findings
    ) -> Diagnosis: ...

    async def plan_remediation(
        self, ctx: RunContext, incident: Incident, diagnosis: Diagnosis
    ) -> RemediationPlan: ...


def create_brain(model: str) -> Brain:
    """`model` is "provider:model", or "baseline" (or empty) for the rule-based version."""
    if model in ("", "baseline"):
        from app.agents.baseline import BaselineBrain

        return BaselineBrain()
    from app.agents.llm import LLMBrain, load_chat_model

    return LLMBrain(load_chat_model(model), model)
