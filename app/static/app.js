"use strict";
// Everything shown here can contain log text or model output, so it is only ever inserted as
// text (never as HTML).

const $ = (id) => document.getElementById(id);
const KEY = "api-key";
const AGENTS = {
  supervisor: "Supervisor",
  log_analyst: "Log analyst",
  metrics_analyst: "Metrics analyst",
  root_cause_synthesizer: "Root cause",
  remediation_planner: "Planner",
  human: "Approval",
  executor: "Dry run",
  system: "System",
};
const COLUMNS = [
  ["supervisor"],
  ["log_analyst", "metrics_analyst"],
  ["root_cause_synthesizer"],
  ["remediation_planner"],
  ["human"],
  ["executor"],
];
const state = { incidents: [], waiting: new Set(), incident: null, run: null, steps: [], error: "" };
let watching = null; // AbortController of the event stream being followed

function el(tag, props = {}, ...children) {
  const { dataset, ...rest } = props;
  const node = Object.assign(document.createElement(tag), rest);
  Object.assign(node.dataset, dataset);
  node.append(...children.filter((child) => child !== null && child !== undefined && child !== ""));
  return node;
}

class ApiError extends Error {
  constructor(status, message) {
    super(message);
    this.status = status;
  }
}

async function api(path, options = {}) {
  const headers = { "X-API-Key": sessionStorage.getItem(KEY) ?? "" };
  if (options.body) headers["Content-Type"] = "application/json";
  const response = await fetch(path, { ...options, headers: { ...headers, ...options.headers } });
  if (response.ok) return response;
  const body = await response.json().catch(() => ({}));
  const message = typeof body.detail === "string" ? body.detail : `Request failed (${response.status})`;
  if (response.status === 401) signOut("That is not this app's key. Check API_KEY in .env.");
  throw new ApiError(response.status, message);
}
const getJson = async (path) => (await api(path)).json();

// ---------- signing in

function signOut(message = "") {
  watching?.abort();
  sessionStorage.removeItem(KEY);
  Object.assign(state, { incident: null, run: null, steps: [] });
  $("workspace").hidden = $("sign-out").hidden = true;
  $("sign-in").hidden = false;
  $("sign-in-error").textContent = message;
  $("key").focus();
}

async function signIn() {
  try {
    await loadIncidents();
  } catch (error) {
    if (error.status !== 401) signOut(error.message);
    return;
  }
  $("sign-in").hidden = true;
  $("workspace").hidden = $("sign-out").hidden = false;
  $("key").value = "";
  const linked = state.incidents.find((row) => row.id === location.hash.slice(1));
  if (linked ?? state.incidents[0]) await select((linked ?? state.incidents[0]).id);
  else render();
}

$("sign-in").addEventListener("submit", (event) => {
  event.preventDefault();
  sessionStorage.setItem(KEY, $("key").value.trim());
  signIn();
});
$("sign-out").addEventListener("click", () => signOut());

// ---------- loading

async function loadIncidents() {
  const [incidents, approvals] = await Promise.all([getJson("/incidents"), getJson("/approvals")]);
  state.incidents = incidents;
  state.waiting = new Set(approvals.map((row) => row.incident_id));
}

async function select(id) {
  watching?.abort();
  Object.assign(state, {
    incident: state.incidents.find((row) => row.id === id), run: null, steps: [], error: "",
  });
  history.replaceState(null, "", `#${id}`);
  render();
  try {
    const { runs } = await getJson(`/incidents/${id}/trace`);
    if (state.incident?.id !== id || !runs.length) return;
    const { steps, ...latest } = runs[0];
    state.steps = steps;
    state.run = await getJson(`/runs/${latest.id}`);
    if (state.incident?.id !== id) return;
    render();
    if (state.run.status === "running") await follow(state.run.id);
  } catch (error) {
    fail(error, id);
  }
}

function fail(error, incidentId) {
  if (error.name === "AbortError" || state.incident?.id !== incidentId) return;
  state.error = error.message;
  render();
}

/** Show steps as they happen, until the run needs a decision or ends. */
async function follow(runId) {
  watching?.abort();
  const controller = (watching = new AbortController());
  const last = state.steps.at(-1)?.seq ?? 0;
  // EventSource cannot send the API key header, so read the stream with fetch.
  const response = await api(`/runs/${runId}/events`, {
    headers: { "Last-Event-ID": String(last) }, signal: controller.signal,
  });
  const reader = response.body.pipeThrough(new TextDecoderStream()).getReader();
  let buffer = "";
  for (;;) {
    const { value, done } = await reader.read();
    if (done) break;
    buffer += value;
    const events = buffer.split("\n\n");
    buffer = events.pop();
    for (const event of events) {
      const fields = Object.fromEntries(event.split("\n").map((line) => {
        const at = line.indexOf(": ");
        return [line.slice(0, at), line.slice(at + 2)];
      }));
      if (fields.event === "step") state.steps.push(JSON.parse(fields.data));
    }
    if (controller.signal.aborted) return;
    render();
  }
  const run = await getJson(`/runs/${runId}`);
  await loadIncidents();
  if (controller.signal.aborted) return;
  state.run = run;
  render();
  $("announce").textContent = {
    awaiting_approval: "Diagnosis ready. The plan is waiting for approval.",
    completed: "Run completed.",
    failed: "Run failed.",
  }[run.status] ?? "";
}

async function diagnose() {
  const id = state.incident.id;
  Object.assign(state, { run: { status: "running" }, steps: [], error: "" });
  render();
  try {
    const { run_id } = await (await api(`/incidents/${id}/diagnose`, { method: "POST" })).json();
    if (state.incident?.id !== id) return;
    state.run = await getJson(`/runs/${run_id}`);
    await follow(run_id);
  } catch (error) {
    if (state.incident?.id === id && !state.run?.id) state.run = null;
    fail(error, id);
  }
}

async function decide(decision, name) {
  const { incident, run } = state;
  state.run = { ...run, status: "running" };
  state.error = "";
  render();
  try {
    await api(`/approvals/${run.approval_id}`, {
      method: "POST", body: JSON.stringify({ decision, decided_by: name }),
    });
    await follow(run.id);
  } catch (error) {
    if (state.incident?.id === incident.id) {
      state.run = await getJson(`/runs/${run.id}`).catch(() => run);
    }
    fail(error, incident.id);
  }
}

// ---------- rendering

const time = (ts) => new Date(ts).toISOString().slice(11, 16);
const day = (ts) => new Date(ts).toISOString().slice(0, 10);
const words = (text) => text.replaceAll("_", " ");
const plural = (count, noun) => `${count} ${noun}${count === 1 ? "" : "s"}`;

function render() {
  $("incidents").replaceChildren(...state.incidents.map((row) => {
    const button = el("button", { type: "button", onclick: () => select(row.id) },
      el("span", {}, row.title),
      el("span", { className: "meta" },
        el("span", { className: `tag ${row.severity}` }, row.severity),
        day(row.created_at),
        state.waiting.has(row.id) ? el("span", { className: "tag waiting" }, "needs approval") : null));
    button.setAttribute("aria-current", String(row.id === state.incident?.id));
    return el("li", {}, button);
  }));

  // Keep what the user is doing: opened steps, and a name being typed.
  const open = new Set([...document.querySelectorAll(".steps details[open]")].map((d) => d.dataset.seq));
  const { incident, run, steps } = state;
  if (!incident) {
    $("detail").replaceChildren(el("p", { className: "empty" },
      "There are no incidents yet. Load the synthetic data with: python -m app.sim.generate"));
    return;
  }
  $("detail").replaceChildren(...[
    heading(incident, run),
    state.error ? el("p", { className: "error", role: "alert" }, state.error) : null,
    run ? flow(run, steps) : null,
    run?.status === "failed" ? failure(run) : null,
    run?.result?.diagnosis ? diagnosis(run) : null,
    run?.result?.plan ? plan(run) : null,
    run ? timeline(steps, open) : el("p", { className: "empty" },
      "No diagnosis yet. The agents will search logs, metrics and deploys, then propose a plan. ",
      "Nothing is executed without your approval."),
  ].filter(Boolean));
}

function heading(incident, run) {
  const active = ["running", "awaiting_approval"].includes(run?.status);
  const label = run?.status === "running" ? "Working…" : run && !active ? "Diagnose again" : "Diagnose";
  return el("div", { className: "heading" },
    el("div", {},
      el("h2", {}, incident.title),
      incident.description ? el("p", {}, incident.description) : null,
      el("p", { className: "meta" },
        el("span", { className: `tag ${incident.severity}` }, incident.severity),
        `${day(incident.window_start)}, ${time(incident.window_start)}–${time(incident.window_end)} UTC`)),
    run?.status === "awaiting_approval" ? null
      : el("button", { type: "button", className: "primary", disabled: active, onclick: diagnose }, label));
}

/** The decision, as soon as its step arrives; the run itself is only reloaded at the end. */
function decisionOf(run, steps) {
  const step = steps.findLast((s) => s.step_type === "approval");
  return (run.result?.decision ?? step?.output_data)?.decision;
}

/** Work out what each agent is doing from the steps recorded so far. */
function stages(run, allSteps) {
  const lastBrief = allSteps.findLastIndex((s) => s.agent === "supervisor" && s.step_type === "decision");
  const steps = allSteps.slice(Math.max(lastBrief, 0)); // a second round starts the flow again
  const rank = (step) => COLUMNS.findIndex((agents) => agents.includes(step.agent));
  let current = 0;
  for (const step of steps) {
    const finished = ["decision", "approval"].includes(step.step_type);
    current = Math.max(current, rank(step) + (finished ? 1 : 0));
  }
  const rejected = decisionOf(run, allSteps) === "rejected";
  return (column) => {
    if (column < current) return "done";
    if (column === 5 && rejected) return "";
    if (run.status === "completed") return "done";
    if (column > current) return "";
    return { failed: "failed", awaiting_approval: "waiting" }[run.status] ?? "active";
  };
}

function flow(run, steps) {
  const stateOf = stages(run, steps);
  const decision = decisionOf(run, steps);
  const note = { done: "Done", active: "Working", waiting: "Waiting for you", failed: "Stopped", "": "Not started" };
  const list = el("ol", { className: "flow" }, ...COLUMNS.map((agents, column) =>
    el("li", {}, ...agents.map((agent) => {
      const status = stateOf(column);
      const calls = steps.filter((s) => s.agent === agent && s.step_type === "tool_call").length;
      let text = note[status];
      if (agent === "human" && decision) text = decision === "approved" ? "Approved" : "Rejected";
      else if (agent === "executor" && decision === "rejected") text = "Skipped";
      else if (agent === "executor" && status) text = "Nothing changed";
      else if (calls) text = plural(calls, "tool call");
      return el("div", { className: `stage ${status}` }, AGENTS[agent], el("small", {}, text));
    }))));
  list.setAttribute("aria-label", "Progress");
  return list;
}

function failure(run) {
  return el("section", { className: "panel failed" },
    el("h3", {}, "The run stopped with an error"), el("code", {}, run.error ?? "Unknown error"),
    el("p", {}, "Nothing was executed. You can diagnose the incident again."));
}

function facts(entries) {
  return el("dl", { className: "facts" }, ...entries.filter(([, value]) => value).map(([name, value]) =>
    el("div", {}, el("dt", {}, name), el("dd", {}, value))));
}

function diagnosis(run) {
  const found = run.result.diagnosis;
  return el("section", { className: "panel" },
    el("h3", {}, "Diagnosis"),
    el("p", { className: "cause" }, found.root_cause),
    facts([
      ["Service", found.culprit_service],
      ["Failure", words(found.category)],
      ["Version", found.suspect_version],
      ["Confidence", `${Math.round(found.confidence * 100)}%`],
      ["Diagnosed by", run.model === "baseline" ? "Fixed rules (no AI model)" : run.model],
    ]),
    found.evidence.length ? el("details", {},
      el("summary", {}, `Evidence (${found.evidence.length})`),
      el("ul", { className: "plain" }, ...found.evidence.map((line) => el("li", {}, line)))) : null);
}

function plan(run) {
  const { plan: proposed, decision } = run.result;
  const waiting = run.status === "awaiting_approval";
  const status = decision
    ? `${decision.decision === "approved" ? "Approved" : "Rejected"} by ${decision.decided_by}. `
      + (decision.decision === "approved" ? "Every step was recorded as a dry run; nothing was changed." : "Nothing was executed.")
    : "";
  return el("section", { className: `panel ${waiting ? "decide" : ""}` },
    el("h3", {}, "Plan"),
    el("p", {}, proposed.summary),
    el("ol", { className: "plan" }, ...proposed.steps.map((step) =>
      el("li", {}, step.action, el("span", { className: "tag" }, `${step.risk} risk`)))),
    facts([["Runbook", proposed.runbook_title], ["How to check it worked", proposed.verification]]),
    waiting ? decisionForm() : null,
    status ? el("p", {}, el("strong", {}, status)) : null);
}

function decisionForm() {
  const input = el("input", {
    id: "decided-by", required: true, maxLength: 100, autocomplete: "name",
    value: $("decided-by")?.value ?? "",
  });
  const form = el("form", { className: "decision-form" },
    el("div", {}, el("label", { htmlFor: "decided-by" }, "Your name"), input),
    el("button", { className: "primary", value: "approved" }, "Approve (dry run)"),
    el("button", { value: "rejected" }, "Reject"));
  form.addEventListener("submit", (event) => {
    event.preventDefault();
    if (input.value.trim()) decide(event.submitter?.value ?? "rejected", input.value.trim());
  });
  return form;
}

function describe(step) {
  if (step.error) return `Failed: ${step.error}`;
  if (step.tool_name === "dry_run") return step.input_data.action;
  if (step.tool_name) {
    const args = Object.entries(step.input_data ?? {}).filter(([, value]) => value !== null)
      .sort(([a], [b]) => (b === "query") - (a === "query"));
    const list = args.map(([name, value]) => `${name}: ${[value].flat().join(", ")}`).join("; ");
    return words(step.tool_name) + (list ? ` (${list})` : "");
  }
  if (step.step_type === "llm_call") {
    const calls = step.output_data?.tool_calls?.map((call) => words(call.name)) ?? [];
    return calls.length ? `Model asked for: ${calls.join(", ")}` : "Model replied";
  }
  if (step.step_type === "approval") return `${step.output_data.decision} by ${step.output_data.decided_by}`;
  return { supervisor: "Briefed the analysts", root_cause_synthesizer: "Named the root cause",
    remediation_planner: "Proposed a plan" }[step.agent] ?? words(step.step_type);
}

function timeline(steps, open) {
  if (!steps.length) return el("p", { className: "empty" }, "Waiting for the first step…");
  const rows = steps.map((step) => {
    const details = el("details", { dataset: { seq: step.seq }, open: open.has(String(step.seq)) },
      el("summary", {},
        el("span", { className: "num" }, String(step.seq)),
        el("span", {}, AGENTS[step.agent] ?? step.agent),
        el("span", { className: `what ${step.error ? "error" : ""}` }, describe(step)),
        el("span", { className: "time" }, step.latency_ms === null ? "" : `${step.latency_ms} ms`)));
    const fill = () => {
      if (!details.open || details.children.length > 1) return;
      const { input_data: input, output_data: output, error } = step;
      details.append(el("pre", {}, JSON.stringify({ input, output, ...(error && { error }) }, null, 2)));
    };
    details.addEventListener("toggle", fill);
    fill();
    return el("li", {}, details);
  });
  return el("section", {}, el("h3", {}, "What the agents did"), el("ul", { className: "steps" }, ...rows));
}

if (sessionStorage.getItem(KEY)) signIn();
else signOut();
