"""Test doubles for the language model and the tools."""

import json
from typing import Any

from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage
from langchain_core.outputs import ChatGeneration, ChatResult

from app.agents.schemas import Incident

INCIDENT = Incident(
    id="00000000-0000-0000-0000-000000000001",
    title="api: errors",
    severity="sev2",
    window_start="2026-03-02T09:00:00Z",
    window_end="2026-03-02T10:00:00Z",
)
BRIEF = {"log_focus": "errors", "metrics_focus": "latency"}
FINDINGS = {"summary": "s", "findings": [{"service": "api", "statement": "it broke"}]}
DIAGNOSIS = {
    "root_cause": "bad release",
    "culprit_service": "api",
    "category": "bad_deploy",
    "suspect_version": "v2",
    "confidence": 0.9,
    "evidence": ["it broke"],
}
PLAN = {
    "summary": "roll back",
    "steps": [{"action": "Roll back api", "service": "api", "risk": "low"}],
    "verification": "errors stop",
}


class ScriptedModel(BaseChatModel):
    """Answers each agent from its own list of replies: a dict (JSON), a string, or tool calls."""

    script: dict[str, list[Any]]
    seen: list[Any] = []

    @property
    def _llm_type(self) -> str:
        return "scripted"

    def bind_tools(self, tools, **kwargs):
        return self

    def _generate(self, messages, stop=None, run_manager=None, **kwargs) -> ChatResult:
        self.seen.append(list(messages))
        role = next(role for role in self.script if f"the {role} in" in messages[0].text)
        reply = self.script[role].pop(0)
        if isinstance(reply, Exception):
            raise reply
        if isinstance(reply, list):
            calls = [{"name": n, "args": a, "id": f"c{i}"} for i, (n, a) in enumerate(reply)]
            message = AIMessage("", tool_calls=calls)
        else:
            message = AIMessage(reply if isinstance(reply, str) else json.dumps(reply))
        return ChatResult(generations=[ChatGeneration(message=message)])


def script(**overrides) -> dict[str, list[Any]]:
    replies = {
        "supervisor": [BRIEF],
        "log analyst": [FINDINGS],
        "metrics analyst": [FINDINGS],
        "root-cause synthesizer": [DIAGNOSIS],
        "remediation planner": [PLAN],
    }
    return replies | {
        key.replace("_", " ").replace("root cause", "root-cause"): value
        for key, value in overrides.items()
    }


class StubToolBox:
    async def call(self, name: str, arguments: dict) -> list:
        return [{"tool": name}]
