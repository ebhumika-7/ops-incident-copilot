-- Ops Incident Copilot schema (M0).
-- Runs automatically the first time the db container starts (docker-entrypoint-initdb.d).
-- After editing: docker compose down -v && docker compose up --build   (this wipes local data)
-- Embedding size 384 matches BAAI/bge-small-en-v1.5 (see docs/BUILD_LOG.md, D-001).

CREATE EXTENSION IF NOT EXISTS vector;

-- ---------- Synthetic system being monitored ----------

CREATE TABLE services (
    name        text PRIMARY KEY,
    tier        text NOT NULL DEFAULT 'standard',
    owner_team  text
);

CREATE TABLE log_events (
    id           bigserial PRIMARY KEY,
    ts           timestamptz NOT NULL,
    service      text NOT NULL REFERENCES services (name),
    level        text NOT NULL,
    message      text NOT NULL,
    attributes   jsonb NOT NULL DEFAULT '{}'::jsonb,
    embedding    vector(384),
    message_tsv  tsvector GENERATED ALWAYS AS (to_tsvector('english', message)) STORED
);
CREATE INDEX log_events_service_ts_idx ON log_events (service, ts DESC);
CREATE INDEX log_events_tsv_idx ON log_events USING gin (message_tsv);
CREATE INDEX log_events_embedding_idx ON log_events USING hnsw (embedding vector_cosine_ops);

CREATE TABLE metrics (
    ts       timestamptz NOT NULL,
    service  text NOT NULL REFERENCES services (name),
    metric   text NOT NULL,
    value    double precision NOT NULL,
    PRIMARY KEY (service, metric, ts)
);

CREATE TABLE deployments (
    id       bigserial PRIMARY KEY,
    ts       timestamptz NOT NULL,
    service  text NOT NULL REFERENCES services (name),
    version  text NOT NULL,
    summary  text
);
CREATE INDEX deployments_service_ts_idx ON deployments (service, ts DESC);

CREATE TABLE runbooks (
    id           serial PRIMARY KEY,
    title        text NOT NULL,
    content      text NOT NULL,
    embedding    vector(384),
    content_tsv  tsvector GENERATED ALWAYS AS (to_tsvector('english', title || ' ' || content)) STORED
);
CREATE INDEX runbooks_tsv_idx ON runbooks USING gin (content_tsv);
CREATE INDEX runbooks_embedding_idx ON runbooks USING hnsw (embedding vector_cosine_ops);

-- ---------- Incidents and agent traces ----------

CREATE TABLE incidents (
    id            uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    title         text NOT NULL,
    description   text,
    severity      text NOT NULL DEFAULT 'sev3',
    status        text NOT NULL DEFAULT 'open',
    window_start  timestamptz,
    window_end    timestamptz,
    created_at    timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE agent_runs (
    id           uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    incident_id  uuid NOT NULL REFERENCES incidents (id) ON DELETE CASCADE,
    status       text NOT NULL DEFAULT 'running',  -- running | awaiting_approval | completed | failed
    thread_id    text,                            -- LangGraph checkpoint thread (M5)
    model        text,
    result       jsonb,                           -- final diagnosis and remediation plan
    started_at   timestamptz NOT NULL DEFAULT now(),
    finished_at  timestamptz
);
CREATE INDEX agent_runs_incident_idx ON agent_runs (incident_id);

-- One row per agent step: every LLM call, tool call, decision and error in a run.
CREATE TABLE agent_steps (
    id           bigserial PRIMARY KEY,
    run_id       uuid NOT NULL REFERENCES agent_runs (id) ON DELETE CASCADE,
    seq          integer NOT NULL,
    agent        text NOT NULL,   -- supervisor | log_analyst | metrics_analyst | ...
    step_type    text NOT NULL,   -- llm_call | tool_call | decision | approval | error
    tool_name    text,
    input_data   jsonb,
    output_data  jsonb,
    latency_ms   integer,
    error        text,
    created_at   timestamptz NOT NULL DEFAULT now(),
    UNIQUE (run_id, seq)
);

-- Human-approval gate: a proposed plan waits here until someone decides.
CREATE TABLE approvals (
    id             uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    run_id         uuid NOT NULL REFERENCES agent_runs (id) ON DELETE CASCADE,
    proposed_plan  jsonb NOT NULL,
    decision       text CHECK (decision IN ('approved', 'rejected')),  -- NULL while pending
    decided_by     text,
    comment        text,
    requested_at   timestamptz NOT NULL DEFAULT now(),
    decided_at     timestamptz
);
CREATE INDEX approvals_run_idx ON approvals (run_id);
