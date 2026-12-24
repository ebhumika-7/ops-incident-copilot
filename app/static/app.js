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
const STAGES = ["Triage", "Investigation", "Root cause", "Plan", "Approval", "Dry run"]; // one per column
const state = {
  incidents: [], filter: "all", view: "overview", incident: null, run: null, steps: [], error: "",
  signals: null, service: null, // the metrics of the incident window, and the service picked to highlight
};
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
  $("workspace").hidden = true;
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
  $("workspace").hidden = false;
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
  state.incidents = await getJson("/incidents");
}

async function select(id) {
  watching?.abort();
  Object.assign(state, {
    incident: state.incidents.find((row) => row.id === id), run: null, steps: [], error: "",
    view: "overview", signals: null, service: null,
  });
  charts.clear();
  history.replaceState(null, "", `#${id}`);
  render();
  loadSignals(id);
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

/** The charts are extra: without them the page still works. */
async function loadSignals(id) {
  const signals = await getJson(`/incidents/${id}/signals`).catch(() => ({ metrics: {}, deployments: [] }));
  if (state.incident?.id !== id) return;
  state.signals = signals;
  render();
}

function markRunning() {
  const row = state.incidents.find((incident) => incident.id === state.incident.id);
  if (row) row.run_status = "running";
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
  Object.assign(state, { run: { status: "running" }, steps: [], error: "", view: "overview" });
  markRunning();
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

async function decide(decision, name, comment) {
  const { incident, run } = state;
  state.run = { ...run, status: "running" };
  state.error = "";
  markRunning();
  render();
  try {
    await api(`/approvals/${run.approval_id}`, {
      method: "POST", body: JSON.stringify({ decision, decided_by: name, comment: comment || null }),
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
const day = (ts) => new Date(ts).toLocaleDateString("en-GB", { day: "numeric", month: "short", year: "numeric", timeZone: "UTC" });
const words = (text) => text.replaceAll("_", " ");
const plural = (count, noun) => `${count} ${noun}${count === 1 ? "" : "s"}`;
const number = (value) => value.toLocaleString("en", { maximumFractionDigits: Math.abs(value) < 10 ? 1 : 0 });
const SEVERITY = { sev1: "bad", sev2: "warn", sev3: "" };
const severity = (incident) =>
  el("span", { className: `tag sev ${SEVERITY[incident.severity] ?? ""}` }, incident.severity.toUpperCase());

function statusTag(status, decision) {
  const [tone, text] = {
    running: ["info", "Investigating"],
    awaiting_approval: ["warn", "Needs approval"],
    failed: ["bad", "Run failed"],
    completed: decision === "rejected" ? ["", "Plan rejected"] : ["good", "Plan approved"],
  }[status] ?? ["", "Not diagnosed"];
  return el("span", { className: `tag dot ${tone}` }, text);
}

function render() {
  renderList();
  // Keep what the user is doing: opened steps, the focused control, and text being typed.
  const open = new Set([...document.querySelectorAll(".steps details[open]")].map((d) => d.dataset.seq));
  const focused = document.activeElement?.id;
  const { incident, run, steps, view } = state;
  if (!incident) {
    $("detail").replaceChildren(el("div", { className: "body" }, el("section", { className: "panel empty-state" },
      el("h3", {}, "No incidents yet"),
      el("p", {}, "Load the synthetic data with: python -m app.sim.generate"))));
    return;
  }
  const content = {
    overview: () => overview(run, steps, open),
    signals: () => [signalsView()],
    activity: () => [panel("What the agents did", run ? timeline(steps, open) : el("p", { className: "hint" }, "Nothing yet. Start a diagnosis first."))],
  }[view]();
  $("detail").replaceChildren(heading(incident, run), el("div", { className: "body" },
    state.error ? el("p", { className: "error", role: "alert" }, state.error) : null,
    ...content));
  if (focused && document.activeElement?.id !== focused) $(focused)?.focus({ preventScroll: true });
}

function renderList() {
  const waiting = state.incidents.filter((row) => row.run_status === "awaiting_approval").length;
  const filters = { all: "All", waiting: `Needs approval${waiting ? ` (${waiting})` : ""}` };
  $("filter").replaceChildren(...Object.entries(filters).map(([name, label]) => {
    const button = el("button", { type: "button", id: `filter-${name}`, onclick: () => {
      state.filter = name;
      renderList();
      $(`filter-${name}`).focus();
    } }, label);
    button.setAttribute("aria-pressed", String(state.filter === name));
    return button;
  }));
  const wanted = $("search").value.trim().toLowerCase();
  const rows = state.incidents.filter((row) =>
    (state.filter === "all" || row.run_status === "awaiting_approval")
    && `${row.title} ${row.description ?? ""} ${row.severity}`.toLowerCase().includes(wanted));
  $("incidents").replaceChildren(...rows.map((row) => {
    const button = el("button", { type: "button", id: `incident-${row.id}`, onclick: () => select(row.id) },
      el("strong", {}, row.title),
      el("span", { className: "meta" }, severity(row), statusTag(row.run_status, row.decision),
        el("span", { className: "when" }, day(row.window_start ?? row.created_at).slice(0, -5))));
    button.setAttribute("aria-current", String(row.id === state.incident?.id));
    return el("li", {}, button);
  }), ...(rows.length ? [] : [el("li", { className: "none" }, "No matching incidents.")]));
}
$("search").addEventListener("input", renderList);

function heading(incident, run) {
  const label = run?.status === "running" ? "Investigating…" : run ? "Diagnose again" : "Start diagnosis";
  const views = { overview: ["Overview"], signals: ["Signals"], activity: ["Activity", state.steps.length || ""] };
  return el("header", { className: "heading" },
    el("div", { className: "title" },
      el("div", {},
        el("p", { className: "meta" }, severity(incident), statusTag(run?.status, decisionOf(run ?? {}, state.steps)),
          incident.window_start ? `${day(incident.window_start)}, ${time(incident.window_start)}–${time(incident.window_end)} UTC` : null),
        el("h2", {}, incident.title),
        incident.description ? el("p", {}, incident.description) : null),
      run?.status === "awaiting_approval" ? null : el("button", {
        type: "button", id: "diagnose", className: run ? "" : "primary",
        disabled: run?.status === "running", onclick: diagnose,
      }, label)),
    el("nav", { className: "views", ariaLabel: "Incident views" }, ...Object.entries(views).map(([name, [text, count]]) => {
      const button = el("button", { type: "button", id: `view-${name}`, onclick: () => { state.view = name; render(); } },
        text, count ? el("span", {}, ` ${count}`) : null);
      button.setAttribute("aria-current", String(state.view === name));
      return button;
    })));
}

function panel(title, ...children) {
  return el("section", { className: "panel" }, el("h3", {}, title), ...children);
}

function overview(run, steps, open) {
  if (!run) {
    return [el("section", { className: "panel empty-state" },
      el("h3", {}, "This incident has not been diagnosed"),
      el("p", {}, "The agents will search logs, metrics and deploys, name the most likely cause, and propose a plan. Nothing is executed without your approval."),
    ), affected()];
  }
  const result = run.result ?? {};
  return [
    flow(run, steps),
    el("div", { className: "columns" },
      el("div", {},
        run.status === "failed" ? failure(run) : null,
        result.diagnosis ? diagnosis(run) : null,
        result.plan ? plan(run) : null,
        !result.diagnosis && run.status === "running" ? panel("Latest activity", timeline(steps.slice(-8), open)) : null,
        result.diagnosis ? affected() : null),
      el("div", { className: "rail" },
        run.status === "awaiting_approval" ? decisionForm() : null,
        result.decision ? decided(result.decision) : null,
        runDetails(run, steps))),
  ];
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

const ICONS = { done: "M3 8.5l3.2 3.2L13 5", waiting: "M8 4v4.5l2.5 1.5", failed: "M4.5 4.5l7 7M11.5 4.5l-7 7" };
function svg(tag, attributes = {}, ...children) {
  const node = document.createElementNS("http://www.w3.org/2000/svg", tag);
  for (const [name, value] of Object.entries(attributes)) node.setAttribute(name, value);
  node.append(...children);
  return node;
}

function flow(run, steps) {
  const stateOf = stages(run, steps);
  const decision = decisionOf(run, steps);
  const note = { done: "Done", active: "Working", waiting: "Waiting for you", failed: "Stopped", "": "Not started" };
  const list = el("ol", { className: "panel flow" }, ...COLUMNS.map((agents, column) => {
    const status = stateOf(column);
    const calls = steps.filter((s) => agents.includes(s.agent) && s.step_type === "tool_call").length;
    let text = note[status];
    if (column === 4 && decision) text = decision === "approved" ? "Approved" : "Rejected";
    else if (column === 5 && decision === "rejected") text = "Skipped";
    else if (column === 5 && status === "done") text = "Nothing changed";
    else if (calls) text = plural(calls, "tool call");
    return el("li", { className: status },
      el("span", { className: "mark" }, ICONS[status] ? svg("svg", { viewBox: "0 0 16 16", "aria-hidden": "true" }, svg("path", { d: ICONS[status] })) : null),
      el("span", { className: "stage" }, STAGES[column], el("small", {}, text)));
  }));
  list.setAttribute("aria-label", "Progress");
  return list;
}

function failure(run) {
  const box = panel("The run stopped with an error", el("code", {}, run.error ?? "Unknown error"),
    el("p", {}, "Nothing was executed. You can diagnose the incident again."));
  box.classList.add("failed");
  return box;
}

function facts(entries) {
  return el("dl", { className: "facts" }, ...entries.filter(([, value]) => value).map(([name, value, extra]) =>
    el("div", {}, el("dt", {}, name), el("dd", {}, value, extra ?? null))));
}

function diagnosis(run) {
  const found = run.result.diagnosis;
  const percent = Math.round(found.confidence * 100);
  const bar = el("i");
  bar.style.width = `${percent}%`;
  return panel("Root cause",
    el("p", { className: "cause" }, found.root_cause),
    facts([
      ["Service", found.culprit_service],
      ["Failure", words(found.category)],
      ["Version", found.suspect_version],
      ["Confidence", `${percent}%`, el("div", { className: "meter" }, bar)],
    ]),
    found.evidence.length ? el("details", {},
      el("summary", {}, `Evidence (${found.evidence.length})`),
      el("ul", { className: "evidence" }, ...found.evidence.map((line) => el("li", {}, line)))) : null);
}

function plan(run) {
  const proposed = run.result.plan;
  const tone = { high: "bad", medium: "warn", low: "good" };
  return panel("Remediation plan",
    el("p", {}, proposed.summary),
    el("ol", { className: "plan" }, ...proposed.steps.map((step) =>
      el("li", {}, el("span", {}, step.action),
        el("span", { className: `tag ${tone[step.risk] ?? ""}` }, `${step.risk} risk`)))),
    facts([["Runbook", proposed.runbook_title], ["How to check it worked", proposed.verification]]));
}

function decided({ decision, decided_by: name, comment }) {
  const approved = decision === "approved";
  return panel("Decision",
    el("p", {}, el("strong", {}, `${approved ? "Approved" : "Rejected"} by ${name}`)),
    comment ? el("p", {}, comment) : null,
    el("p", { className: "hint" }, approved ? "Every step was recorded as a dry run. Nothing was changed." : "Nothing was executed."));
}

function runDetails(run, steps) {
  const seconds = run.started_at && run.finished_at ? (new Date(run.finished_at) - new Date(run.started_at)) / 1000 : null;
  return panel("Run details", facts([
    ["Diagnosed by", run.model ? (run.model === "baseline" ? "Fixed rules (no AI model)" : run.model) : ""],
    ["Started", run.started_at ? `${day(run.started_at)}, ${time(run.started_at)} UTC` : ""],
    ["Total time, with approval", seconds === null ? "" : seconds < 90 ? `${Math.max(1, Math.round(seconds))} s` : `${Math.round(seconds / 60)} min`],
    ["Tool calls", String(steps.filter((s) => s.step_type === "tool_call" && s.agent !== "executor").length)],
  ]));
}

function decisionForm() {
  const name = el("input", {
    id: "decided-by", required: true, maxLength: 100, autocomplete: "name", value: $("decided-by")?.value ?? "",
  });
  const comment = el("textarea", { id: "comment", maxLength: 2000, value: $("comment")?.value ?? "" });
  const form = el("form", { className: "decision-form" },
    el("div", {}, el("label", { htmlFor: "decided-by" }, "Your name"), name),
    el("div", {}, el("label", { htmlFor: "comment" }, "Comment (optional)"), comment),
    el("div", { className: "actions" },
      el("button", { className: "primary", value: "approved" }, "Approve (dry run)"),
      el("button", { value: "rejected" }, "Reject")));
  form.addEventListener("submit", (event) => {
    event.preventDefault();
    if (name.value.trim()) decide(event.submitter?.value ?? "rejected", name.value.trim(), comment.value.trim());
  });
  const box = panel("Your approval is needed",
    el("p", { className: "hint" }, "Review the plan first. Approving records each step as a dry run and changes nothing."), form);
  box.classList.add("decide");
  return box;
}

// ---------- charts

const METRICS = {
  error_rate_pct: ["Error rate", "%"], latency_p95_ms: ["Latency, p95", " ms"], cpu_pct: ["CPU", "%"],
  db_connections: ["Database connections", ""], memory_mb: ["Memory", " MB"], request_rate_rps: ["Requests", "/s"],
};

/** The service to highlight: the user's choice, else the diagnosed one, else the alerting one. */
function focusService() {
  const names = [...new Set(Object.values(state.signals.metrics).flatMap((services) => Object.keys(services)))].sort();
  const options = [state.service, state.run?.result?.diagnosis?.culprit_service, state.incident.title.split(":")[0]];
  return [options.find((name) => names.includes(name)) ?? names[0], names];
}

/** Normal is the median of the first fifth of the window, as in the metrics tool. */
function normalAndPeak(points) {
  const start = points.slice(0, Math.max(1, Math.floor(points.length / 5))).map(([, value]) => value).sort((a, b) => a - b);
  const peak = points.reduce((max, [, value]) => Math.max(max, value), -Infinity);
  return [start[Math.floor(start.length / 2)], peak];
}

const charts = new Map(); // drawn once, so live updates do not disturb a chart being read
function chart(metric, service) {
  const key = [state.incident.id, metric, service, state.view].join("|");
  if (!charts.has(key)) charts.set(key, drawChart(metric, service));
  return charts.get(key);
}

function drawChart(metric, service) {
  const [title, unit] = METRICS[metric];
  const services = state.signals.metrics[metric];
  const [normal, peak] = normalAndPeak(services[service]);
  const [W, H, LEFT, TOP, BOTTOM] = [340, 160, 38, 16, 20];
  const from = +new Date(state.signals.start), to = +new Date(state.signals.end);
  const highest = Math.max(...Object.values(services).flat().map(([, value]) => value), 0.001);
  const unitStep = 10 ** Math.floor(Math.log10(highest));
  const top = [1, 2, 3, 4, 5, 6, 8, 10].find((n) => n * unitStep >= highest) * unitStep;
  const x = (ts) => LEFT + (W - LEFT - 6) * (+new Date(ts) - from) / (to - from);
  const y = (value) => TOP + (H - TOP - BOTTOM) * (1 - value / top);
  const line = ([name, points]) => svg("path", {
    class: name === service ? "line main" : "line",
    d: points.map(([ts, value], i) => `${i ? "L" : "M"}${x(ts).toFixed(1)} ${y(value).toFixed(1)}`).join(""),
  });
  const others = Object.entries(services).filter(([name]) => name !== service);
  const deploys = state.signals.deployments.filter((row) => row.service === service);
  const cursor = svg("g", { visibility: "hidden" },
    svg("line", { class: "cursor", y1: TOP, y2: H - BOTTOM }), svg("circle", { class: "point", r: 4 }));
  const picture = svg("svg", { viewBox: `0 0 ${W} ${H}`, tabindex: 0, role: "img",
    "aria-label": `${title} for ${service}: normal ${number(normal)}${unit}, peak ${number(peak)}${unit}. Use the arrow keys to read values.` },
    ...[0, top / 2, top].flatMap((value) => [
      svg("line", { class: "grid", x1: LEFT, x2: W - 6, y1: y(value), y2: y(value) }),
      svg("text", { x: LEFT - 6, y: y(value) + 3.5, "text-anchor": "end" }, value >= 10000 ? `${value / 1000}k` : number(value))]),
    ...[from, (from + to) / 2, to].map((ts, i) =>
      svg("text", { x: x(ts), y: H - 4, "text-anchor": ["start", "middle", "end"][i] }, time(ts))),
    ...others.map(line), line([service, services[service]]),
    ...deploys.flatMap((row) => [
      svg("line", { class: "deploy", x1: x(row.ts), x2: x(row.ts), y1: TOP, y2: H - BOTTOM }),
      svg("text", { class: "deploy-label", x: x(row.ts), y: TOP - 5, "text-anchor": "middle" }, row.version)]),
    cursor);
  const tip = el("div", { className: "tip", hidden: true });
  const points = services[service];
  let index = points.length - 1;
  const show = () => {
    const [ts, value] = points[index];
    cursor.setAttribute("visibility", "visible");
    cursor.firstChild.setAttribute("x1", x(ts));
    cursor.firstChild.setAttribute("x2", x(ts));
    cursor.lastChild.setAttribute("cx", x(ts));
    cursor.lastChild.setAttribute("cy", y(value));
    const rows = Object.entries(services).map(([name, list]) => [name, list.find(([at]) => at === ts)?.[1]])
      .filter(([, v]) => v !== undefined).sort((a, b) => b[1] - a[1]);
    tip.replaceChildren(el("strong", {}, `${time(ts)} UTC`), ...rows.map(([name, v]) =>
      el("div", { className: name === service ? "main" : "" }, el("span", {}, name), el("span", {}, `${number(v)}${unit}`))));
    tip.hidden = false;
    const width = picture.clientWidth, at = (x(ts) / W) * width;
    tip.style.left = `${Math.max(0, at > width / 2 ? at - tip.offsetWidth - 12 : at + 12)}px`;
  };
  const hide = () => { tip.hidden = true; cursor.setAttribute("visibility", "hidden"); };
  picture.addEventListener("pointermove", (event) => {
    const box = picture.getBoundingClientRect();
    const at = from + (to - from) * (((event.clientX - box.left) / box.width) * W - LEFT) / (W - LEFT - 6);
    const distance = ([ts]) => Math.abs(+new Date(ts) - at);
    index = points.reduce((best, point, i) => (distance(point) < distance(points[best]) ? i : best), 0);
    show();
  });
  picture.addEventListener("pointerleave", hide);
  picture.addEventListener("blur", hide);
  picture.addEventListener("keydown", (event) => {
    const move = { ArrowLeft: -1, ArrowRight: 1 }[event.key];
    if (!move) return;
    event.preventDefault();
    index = Math.min(points.length - 1, Math.max(0, index + move));
    show();
  });
  return el("div", { className: "chart" }, el("h4", {}, title),
    el("p", {}, "Normal ", el("b", {}, number(normal) + unit), ", peak ", el("b", {}, number(peak) + unit)), picture, tip);
}

function legend(service) {
  const hasDeploy = state.signals.deployments.some((row) => row.service === service);
  return el("p", { className: "legend" }, el("span", { className: "main" }, service), el("span", {}, "Other services"),
    hasDeploy ? el("span", { className: "deploy" }, "Deploy") : null);
}

const hasSignals = () => Object.keys(state.signals?.metrics ?? {}).length > 0;

/** Up to three metrics that rose most on the highlighted service. */
function affected() {
  if (!hasSignals()) return null;
  const [service] = focusService();
  const change = (metric) => {
    const [normal, peak] = normalAndPeak(state.signals.metrics[metric][service]);
    return peak / Math.max(normal, 0.01);
  };
  const metrics = Object.keys(METRICS)
    .filter((metric) => state.signals.metrics[metric]?.[service] && change(metric) >= 1.5)
    .sort((a, b) => change(b) - change(a)).slice(0, 3);
  if (!metrics.length) return null;
  return panel(`Biggest changes in ${service}`, legend(service),
    el("div", { className: "charts" }, ...metrics.map((metric) => chart(metric, service))));
}

function signalsView() {
  if (!state.signals) return panel("Signals", el("p", { className: "hint" }, "Loading metrics…"));
  if (!hasSignals()) return panel("Signals", el("p", { className: "hint" }, "There are no metrics for this incident's time window."));
  const [service, names] = focusService();
  const picker = el("select", { id: "service", onchange: () => { state.service = picker.value; render(); } },
    ...names.map((name) => el("option", { value: name, selected: name === service }, name)));
  const metrics = Object.keys(METRICS).filter((metric) => state.signals.metrics[metric]?.[service]);
  const table = (head, rows) => el("div", { className: "scroll" }, el("table", {},
    el("thead", {}, el("tr", {}, ...head.map((name) => el("th", { scope: "col", className: ["Normal", "Peak"].includes(name) ? "number" : "" }, name)))),
    el("tbody", {}, ...rows)));
  const { deployments } = state.signals;
  return el("div", { className: "body-group" },
    el("section", { className: "panel" },
      el("div", { className: "panel-head" }, el("h3", {}, "Signals during the incident"),
        el("div", { className: "pick" }, el("label", { htmlFor: "service" }, "Highlight"), picker)),
      legend(service),
      el("div", { className: "charts" }, ...metrics.map((metric) => chart(metric, service))),
      el("details", {}, el("summary", {}, "Show as a table"), table(["Service", "Metric", "Normal", "Peak"],
        names.flatMap((name) => Object.keys(METRICS).filter((metric) => state.signals.metrics[metric]?.[name]).map((metric) => {
          const values = normalAndPeak(state.signals.metrics[metric][name]);
          return el("tr", {}, el("td", {}, name), el("td", {}, METRICS[metric][0]),
            ...values.map((value) => el("td", { className: "number" }, number(value) + METRICS[metric][1])));
        }))))),
    panel("Deploys in this window", deployments.length ? table(["Time (UTC)", "Service", "Version", "Change"],
      deployments.map((row) => el("tr", {}, el("td", {}, time(row.ts)), el("td", {}, row.service), el("td", {}, row.version), el("td", {}, row.summary))))
      : el("p", { className: "hint" }, "No deploys.")));
}

// ---------- activity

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
  if (!steps.length) return el("p", { className: "hint" }, "Waiting for the first step…");
  const rows = steps.map((step) => {
    const details = el("details", { dataset: { seq: step.seq }, open: open.has(String(step.seq)) },
      el("summary", {},
        el("span", { className: "num" }, String(step.seq)),
        el("span", { className: "who" }, AGENTS[step.agent] ?? step.agent),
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
  return el("ul", { className: "steps" }, ...rows);
}

if (sessionStorage.getItem(KEY)) signIn();
else signOut();
