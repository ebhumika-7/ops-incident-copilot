#!/usr/bin/env bash
# Creates one GitHub issue per milestone so progress is logged on GitHub.
# Prerequisites: gh CLI installed and logged in (gh auth login); run from inside the repo
# after it has been pushed to GitHub.
set -euo pipefail

create() {
  gh issue create --title "$1" --body "$2"
}

create "M0: Foundation" "Repo layout, Docker Compose (Postgres + pgvector, API), schema, health endpoints, CI. Acceptance: docker compose up starts both services, /health/db reports a pgvector version, CI is green."
create "M1: Synthetic incident world" "Seeded generator for services, logs, metrics and deploys, plus 5-6 failure scenarios with known root causes and a small runbook corpus. Acceptance: one command fills the tables reproducibly."
create "M2: Ingestion and hybrid retrieval" "Local embeddings, pgvector HNSW plus Postgres full-text on logs, fused with Reciprocal Rank Fusion. Acceptance: retrieval tests compare vector-only, keyword-only and hybrid on the scenarios."
create "M3: Tool layer" "Typed tools: search_logs, query_metrics, recent_deploys, search_runbooks. Read-only DB role, parameterized SQL, row and time limits. Acceptance: unit tests including limit and injection cases."
create "M4: LangGraph agent graph" "Supervisor, log analyst and metrics analyst, root-cause synthesizer, remediation planner, with Pydantic structured outputs. Acceptance: runs end to end on every scenario."
create "M5: Approval gate and trace persistence" "LangGraph interrupt with a Postgres checkpointer; every LLM and tool step written to agent_steps; approvals table. Acceptance: a run pauses, survives an API restart, and resumes on approve or reject."
create "M6: API" "POST /incidents, POST /incidents/{id}/diagnose, GET /incidents/{id}/trace, POST /approvals/{id}, streaming, API-key auth. Acceptance: full flow works via HTTP."
create "M7: Evaluation" "Golden scenarios scored for root-cause accuracy, retrieval recall@k and tool-call correctness. Acceptance: results table committed to the README."
create "M8: Polish" "Architecture diagram, demo recording, README with measured results, tagged release."
