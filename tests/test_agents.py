import pytest
from psycopg_pool import AsyncConnectionPool

from app.agents.baseline import BaselineBrain
from app.agents.brain import create_brain
from app.agents.graph import build_graph
from app.agents.llm import MAX_TOOL_ROUNDS, REPEATED, SUBMIT, LLMBrain, LLMError
from app.agents.schemas import Incident
from app.agents.trace import MemoryRecorder, RunContext
from app.aio import run
from app.sim.world import build_world
from app.tools.toolbox import ToolBox
from tests.fakes import DIAGNOSIS, FINDINGS, INCIDENT, PLAN, ScriptedModel, StubToolBox, script


def run_llm(replies):
    model, recorder = ScriptedModel(script=replies), MemoryRecorder()
    context = RunContext(StubToolBox(), recorder)
    graph = build_graph(LLMBrain(model, "test:model"), lambda _: context).compile()
    state = run(graph.ainvoke({"incident": INCIDENT.model_dump(mode="json")}))
    return state, recorder.steps, model


def test_llm_agents_call_tools_and_produce_a_plan():
    calls = [("search_logs", {"query": "a"}), ("search_logs", {"query": "b"})]
    state, steps, model = run_llm(script(log_analyst=[calls, FINDINGS]))
    assert state["diagnosis"]["culprit_service"] == "api"
    assert state["plan"]["steps"][0]["action"] == "Roll back api"
    assert [s["tool_name"] for s in steps if s["step_type"] == "tool_call"] == ["search_logs"] * 2
    assert sum(s["step_type"] == "llm_call" for s in steps) == 6
    final = next(m for m in model.seen if any(x.type == "tool" for x in m))
    assert [m.tool_call_id for m in final if m.type == "tool"] == ["c0", "c1"]


def test_invalid_json_is_sent_back_and_repaired():
    fenced = "Here it is:\n```json\n" + '{"log_focus": "a", "metrics_focus": "b"}' + "\n```"
    state, _, _ = run_llm(
        script(supervisor=[fenced], root_cause_synthesizer=["not json", DIAGNOSIS])
    )
    assert state["brief"]["log_focus"] == "a"
    assert state["plan"]["summary"] == PLAN["summary"]
    with pytest.raises(LLMError, match="valid Brief"):
        run_llm(script(supervisor=["no"] * 3))


def test_a_stray_reply_does_not_restart_the_investigation():
    """Seen with a real model: an unrelated text, after which the planner searched again."""
    search = [("search_runbooks", {"query": "x"})]
    with_null = [("search_runbooks", {"query": "x", "limit": None})]
    answer = [(SUBMIT, PLAN)]
    state, steps, model = run_llm(
        script(remediation_planner=[search, "An unrelated story.", search, with_null, answer])
    )
    assert state["plan"]["summary"] == PLAN["summary"]
    assert [s["tool_name"] for s in steps if s["step_type"] == "tool_call"] == ["search_runbooks"]
    assert "do not repeat the investigation" in next(
        m[-1].text for m in model.seen if "discarded" in m[-1].text
    )
    assert not any("unrelated story" in x.text for x in model.seen[-1])
    assert [x.text for x in model.seen[-1] if x.type == "tool"][1:] == [REPEATED] * 2


def test_a_plan_cannot_name_a_version_nobody_saw():
    def plan(action):
        return PLAN | {"steps": [{"action": action, "service": "api", "risk": "low"}]}

    replies = {"root_cause_synthesizer": [DIAGNOSIS | {"suspect_version": "v4.2.0"}]}
    guess, honest = plan("Go back to v4.1.0."), plan("Go from v4.2.0 to the previous version")
    for wrong, right in (([(SUBMIT, guess)], [(SUBMIT, honest)]), (guess, honest)):
        state, _, _ = run_llm(
            script(**{k: list(v) for k, v in replies.items()}, remediation_planner=[wrong, right])
        )
        assert state["plan"]["steps"][0]["action"] == honest["steps"][0]["action"]
        with pytest.raises(LLMError, match="valid RemediationPlan"):
            run_llm(
                script(**{k: list(v) for k, v in replies.items()}, remediation_planner=[wrong] * 3)
            )


def test_an_agent_cannot_use_tools_it_was_not_given():
    _, steps, model = run_llm(script(log_analyst=[[("search_runbooks", {"query": "x"})], FINDINGS]))
    assert not [s for s in steps if s["step_type"] == "tool_call"]
    assert any("Unknown tool" in m[-1].text for m in model.seen)


def test_answers_can_be_submitted_with_a_tool_call():
    good, bad = [(SUBMIT, FINDINGS)], [(SUBMIT, {"summary": 1})]
    state, steps, _ = run_llm(script(log_analyst=[bad, good]))
    assert state["log_findings"]["summary"] == FINDINGS["summary"]
    assert not [s for s in steps if s["step_type"] == "tool_call"]
    with pytest.raises(LLMError, match="valid Findings"):
        run_llm(script(log_analyst=[bad] * 3))


def test_a_tool_call_rejected_by_the_provider_is_corrected():
    class ProviderError(Exception):
        body = {"error": {"code": "tool_use_failed", "message": "query: too short"}}

    state, steps, _ = run_llm(script(log_analyst=[ProviderError(), FINDINGS]))
    assert state["plan"]
    assert [s["error"] for s in steps if s["step_type"] == "tool_call"] == ["query: too short"]
    with pytest.raises(LLMError, match="malformed replies"):
        run_llm(script(log_analyst=[ProviderError()] * 3))
    with pytest.raises(LLMError, match="model call failed"):
        run_llm(script(log_analyst=[RuntimeError("down")]))


def test_an_unparseable_reply_and_an_invented_tool_are_corrected():
    class Unparseable(Exception):
        body = {"error": {"code": "output_parse_failed", "message": "Parsing failed."}}

    class InventedTool(Exception):
        body = {"error": {"code": "tool_use_failed", "message": "no such tool"}}

    answer = [(SUBMIT, FINDINGS)]
    state, _, model = run_llm(script(metrics_analyst=[Unparseable(), InventedTool(), answer]))
    assert state["plan"]
    assert any(SUBMIT in m[-1].text and '"findings"' in m[-1].text for m in model.seen)


def test_a_dropped_connection_is_retried(monkeypatch):
    class RemoteProtocolError(type("TransportError", (Exception,), {})):
        pass

    monkeypatch.setattr("app.agents.llm.RECONNECT_DELAYS", (0, 0))
    lost = RemoteProtocolError("Server disconnected")
    state, steps, _ = run_llm(script(log_analyst=[lost, lost, FINDINGS]))
    assert state["plan"] and not [s for s in steps if s["step_type"] == "error"]
    with pytest.raises(LLMError, match="RemoteProtocolError"):
        run_llm(script(log_analyst=[lost] * 3))


def test_an_agent_out_of_budget_answers_from_its_evidence():
    over_budget = [[("search_logs", {"query": f"q{n}"})] for n in range(MAX_TOOL_ROUNDS + 1)]
    state, steps, model = run_llm(script(log_analyst=[*over_budget, FINDINGS]))
    assert state["plan"]
    assert sum(s["step_type"] == "tool_call" for s in steps) == MAX_TOOL_ROUNDS
    final = next(m for m in model.seen if "<evidence>" in m[-1].text)
    assert len(final) == 2 and final[-1].text.count("search_logs(") == MAX_TOOL_ROUNDS
    with pytest.raises(LLMError, match="kept calling tools"):
        run_llm(script(log_analyst=[*over_budget, over_budget[0]]))


def test_low_confidence_gets_one_more_round():
    unsure = DIAGNOSIS | {"confidence": 0.1}
    replies = script(root_cause_synthesizer=[unsure, unsure])
    for role in ("supervisor", "log analyst", "metrics analyst"):
        replies[role] = replies[role] * 2
    state, _, _ = run_llm(replies)
    assert state["rounds"] == 2 and state["plan"]


def test_model_configuration_errors_are_clear(monkeypatch):
    assert create_brain("").name == "baseline"
    monkeypatch.setenv("OPENAI_API_KEY", "")
    with pytest.raises(ValueError, match="OPENAI_API_KEY is not set"):
        create_brain("openai:some-model")
    with pytest.raises(ValueError, match="provider:model"):
        create_brain("some-model")
    with pytest.raises(ValueError, match="unknown LLM provider"):
        create_brain("nope:some-model")


@pytest.mark.parametrize(
    "model", ["anthropic:claude-opus-5-6", "openai:gpt-5", "groq:llama", "google_genai:gemini"]
)
def test_every_provider_accepts_our_tool_schemas(model, monkeypatch):
    from app.agents.llm import API_KEYS
    from app.tools.toolbox import TOOLS

    monkeypatch.setenv(API_KEYS[model.partition(":")[0]], "test-key")
    create_brain(model).model.bind_tools([tool.schema() for tool in TOOLS.values()])


@pytest.mark.db
def test_baseline_completes_every_scenario(db_url):
    async def go():
        async with AsyncConnectionPool(db_url, min_size=1, open=False) as pool:
            for row in build_world().incidents:
                incident = Incident(**{**vars(row), "id": str(row.id)})
                box = ToolBox(pool, row.window_start, row.window_end)
                context = RunContext(box, MemoryRecorder())
                graph = build_graph(BaselineBrain(), lambda _, c=context: c).compile()
                state = await graph.ainvoke({"incident": incident.model_dump(mode="json")})
                results.append((row.title, state, context.recorder.steps))

    results = []
    run(go())
    assert len(results) == 6
    for title, state, steps in results:
        assert state["plan"]["steps"] and state["diagnosis"]["evidence"], title
        assert not [s for s in steps if s.get("error")], title
        d = state["diagnosis"]
        print(
            title,
            "->",
            d["culprit_service"],
            d["category"],
            d["suspect_version"],
            d["confidence"],
            state["plan"]["runbook_title"],
        )
