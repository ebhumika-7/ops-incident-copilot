"""Structured outputs passed between the agents."""

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field

Category = Literal[
    "resource_exhaustion",
    "bad_deploy",
    "dependency_slowdown",
    "certificate_expiry",
    "traffic_surge",
    "other",
]


class Incident(BaseModel):
    id: str
    title: str
    description: str | None = None
    severity: str
    window_start: datetime
    window_end: datetime


class Brief(BaseModel):
    """What the supervisor asks the two analysts to look into."""

    log_focus: str
    metrics_focus: str


class Finding(BaseModel):
    service: str | None = Field(None, description="The service this is about.")
    statement: str = Field(description="One observation, with the numbers or log text behind it.")
    started_at: datetime | None = Field(None, description="When it began, if known.")


class Findings(BaseModel):
    summary: str
    findings: list[Finding]


class Diagnosis(BaseModel):
    root_cause: str = Field(description="What failed, why, and how it caused the symptoms.")
    culprit_service: str = Field(description="The service where the problem originates.")
    category: Category = Field(
        description="How the system failed, not what set it off. A deploy or migration that set it "
        "off belongs in suspect_version and does not decide the category. "
        "resource_exhaustion: something finite ran out, such as memory, connections, threads or "
        "disk, through a leak or a missing limit. "
        "dependency_slowdown: a service or database answers too slowly and its callers time out. "
        "certificate_expiry: a certificate or credential expired. "
        "traffic_surge: more requests arrived than there is capacity for. "
        "bad_deploy: released code or configuration is wrong and fails requests directly, with "
        "none of the mechanisms above. "
        "other: none of these."
    )
    suspect_version: str | None = Field(
        None, description="The version of the culprit service that caused it, or null."
    )
    confidence: float = Field(ge=0, le=1)
    evidence: list[str]
    open_questions: list[str] = Field(default_factory=list)


class RemediationStep(BaseModel):
    action: str
    service: str
    risk: Literal["low", "medium", "high"]


class RemediationPlan(BaseModel):
    summary: str
    runbook_title: str | None = Field(None, description="Exact title of the runbook used, if any.")
    steps: list[RemediationStep] = Field(min_length=1)
    verification: str = Field(description="How to confirm the incident is over.")
