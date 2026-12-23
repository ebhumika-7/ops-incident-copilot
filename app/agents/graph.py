"""The LangGraph workflow.

supervisor -> log analyst + metrics analyst (in parallel) -> root-cause synthesizer
           -> remediation planner -> [human approval] -> execute (dry run) or close

If the synthesizer is not confident, the supervisor gets one more round.
The run stops at the approval step until someone decides, however long that takes.
State holds plain JSON-compatible values so that it can be checkpointed.
"""

from collections.abc import Callable
from typing import Protocol, TypedDict

from langgraph.graph import END, START, StateGraph
from langgraph.types import interrupt

from app.agents.brain import Brain
from app.agents.schemas import Brief, Diagnosis, Findings, Incident
from app.agents.trace import RunContext

MIN_CONFIDENCE = 0.4
MAX_ROUNDS = 2


class State(TypedDict, total=False):
    run_id: str
    incident: dict
    rounds: int
    brief: dict
    log_findings: dict
    metric_findings: dict
    diagnosis: dict
    plan: dict
    decision: dict
    executed: list[str]


ContextFactory = Callable[[State], RunContext]


class ApprovalGate(Protocol):
    async def request(self, run_id: str, plan: dict) -> None: ...

    async def is_approved(self, run_id: str) -> bool: ...


def build_graph(
    brain: Brain, context: ContextFactory, gate: ApprovalGate | None = None
) -> StateGraph:
    """Without a gate the graph ends at the plan, and there is nothing that could execute it."""

    async def supervisor(state: State) -> State:
        ctx = context(state)
        previous = state.get("diagnosis")
        brief = await brain.plan_investigation(
            ctx,
            Incident.model_validate(state["incident"]),
            Diagnosis.model_validate(previous) if previous else None,
        )
        rounds = state.get("rounds", 0) + 1
        output = brief.model_dump(mode="json")
        await ctx.recorder.record(
            "supervisor", "decision", input_data={"round": rounds}, output_data=output
        )
        return {"brief": output, "rounds": rounds}

    async def log_analyst(state: State) -> State:
        incident, brief = _incident_and_brief(state)
        findings = await brain.analyze_logs(context(state), incident, brief.log_focus)
        return {"log_findings": findings.model_dump(mode="json")}

    async def metrics_analyst(state: State) -> State:
        incident, brief = _incident_and_brief(state)
        findings = await brain.analyze_metrics(context(state), incident, brief.metrics_focus)
        return {"metric_findings": findings.model_dump(mode="json")}

    async def synthesizer(state: State) -> State:
        ctx = context(state)
        diagnosis = await brain.diagnose(
            ctx,
            Incident.model_validate(state["incident"]),
            Findings.model_validate(state["log_findings"]),
            Findings.model_validate(state["metric_findings"]),
        )
        output = diagnosis.model_dump(mode="json")
        await ctx.recorder.record("root_cause_synthesizer", "decision", output_data=output)
        return {"diagnosis": output}

    async def planner(state: State) -> State:
        ctx = context(state)
        plan = await brain.plan_remediation(
            ctx,
            Incident.model_validate(state["incident"]),
            Diagnosis.model_validate(state["diagnosis"]),
        )
        output = plan.model_dump(mode="json")
        await ctx.recorder.record("remediation_planner", "decision", output_data=output)
        return {"plan": output}

    async def request_approval(state: State) -> State:
        await gate.request(state["run_id"], state["plan"])
        return {}

    async def await_approval(state: State) -> State:
        # interrupt() stops the run here. When it resumes, this node starts again from the top
        # and interrupt() returns the decision, so nothing before it may have side effects.
        decision = interrupt({"plan": state["plan"]})
        await context(state).recorder.record("human", "approval", output_data=decision)
        return {"decision": decision}

    async def execute(state: State) -> State:
        # Check the stored decision too, instead of trusting graph state alone.
        if not await gate.is_approved(state["run_id"]):
            raise PermissionError("refusing to execute a plan that was not approved")
        ctx = context(state)
        executed = []
        for step in state["plan"]["steps"]:
            outcome = f"DRY RUN, nothing was changed: {step['action']}"
            await ctx.recorder.record(
                "executor", "tool_call", tool_name="dry_run", input_data=step, output_data=outcome
            )
            executed.append(outcome)
        return {"executed": executed}

    def after_approval(state: State) -> str:
        return "execute" if state["decision"]["decision"] == "approved" else END

    def after_diagnosis(state: State) -> str:
        unsure = state["diagnosis"]["confidence"] < MIN_CONFIDENCE
        return "supervisor" if unsure and state["rounds"] < MAX_ROUNDS else "planner"

    graph = StateGraph(State)
    for node in (supervisor, log_analyst, metrics_analyst, synthesizer, planner):
        graph.add_node(node.__name__, node)
    graph.add_edge(START, "supervisor")
    graph.add_edge("supervisor", "log_analyst")
    graph.add_edge("supervisor", "metrics_analyst")
    graph.add_edge(["log_analyst", "metrics_analyst"], "synthesizer")
    graph.add_conditional_edges("synthesizer", after_diagnosis, ["supervisor", "planner"])
    if gate is None:
        graph.add_edge("planner", END)
        return graph
    for node in (request_approval, await_approval, execute):
        graph.add_node(node.__name__, node)
    graph.add_edge("planner", "request_approval")
    graph.add_edge("request_approval", "await_approval")
    graph.add_conditional_edges("await_approval", after_approval, ["execute", END])
    graph.add_edge("execute", END)
    return graph


def _incident_and_brief(state: State) -> tuple[Incident, Brief]:
    return Incident.model_validate(state["incident"]), Brief.model_validate(state["brief"])
