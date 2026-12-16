# Roadmap

Each milestone is one GitHub issue and one branch/PR. Tick a box only when its acceptance check passes.

- [ ] **M0 Foundation**: repo layout, Docker Compose (Postgres 17 + pgvector, API), schema, `/health` and `/health/db`, CI. *Check:* `docker compose up` works and `/health/db` shows a pgvector version; CI is green.
- [ ] **M1 Synthetic incident world**: seeded generator for services, logs, metrics and deploys; 5-6 failure scenarios, each with a known root cause; small runbook corpus. *Check:* one command fills the tables reproducibly.
- [ ] **M2 Ingestion + hybrid retrieval**: local embeddings; pgvector HNSW and Postgres full-text on logs, fused with Reciprocal Rank Fusion. *Check:* retrieval tests compare vector-only, keyword-only and hybrid on the scenarios. Report whatever the numbers are.
- [ ] **M3 Tool layer**: typed tools (`search_logs`, `query_metrics`, `recent_deploys`, `search_runbooks`); read-only DB role, parameterized SQL, row and time limits. *Check:* unit tests including limit and injection cases.
- [ ] **M4 Agent graph**: LangGraph supervisor, log analyst and metrics analyst (parallel), root-cause synthesizer, remediation planner; Pydantic structured outputs. *Check:* runs end to end on every scenario.
- [ ] **M5 Approval gate + trace persistence**: LangGraph interrupt with a Postgres checkpointer; every LLM and tool step written to `agent_steps`; `approvals` table. *Check:* a run pauses, survives an API restart, resumes on approve or reject, and nothing executes before approval.
- [ ] **M6 API**: `POST /incidents`, `POST /incidents/{id}/diagnose`, `GET /incidents/{id}/trace`, `POST /approvals/{id}`, streaming, API-key auth.
- [ ] **M7 Evaluation**: golden scenarios scored for root-cause accuracy, retrieval recall@k and tool-call correctness. Results table goes in the README.
- [ ] **M8 Polish**: architecture diagram, demo recording, README with measured results, tagged release.
- [ ] **Stretch**: expose the tools as an MCP server; tracing with Langfuse or OpenTelemetry; public deployment.

## Resume claim -> proof

Until a row is proven in this repo, describe it as planned or in progress.

| Claim in the resume bullet | What must exist | Milestone |
|---|---|---|
| Multi-agent system | LangGraph graph with a supervisor and at least three specialist nodes | M4 |
| Tool-calling agents | Typed tools invoked by the agents; tool calls visible in the trace | M3-M4 |
| Hybrid retrieval | pgvector + full-text search fused with RRF on logs; recall@k comparison | M2, M7 |
| Semantic log search via pgvector | HNSW index on log embeddings; retrieval tests | M2 |
| Structured metrics queries via Postgres | Parameterized, read-only SQL tool with limits | M3 |
| Root causes + remediation plans | Pydantic `Diagnosis` and `RemediationPlan` outputs scored on the scenarios | M4, M7 |
| Human-approval gate | Interrupt/resume plus `approvals` table | M5 |
| Full stack in Docker Compose | `db` and `api` start with one command | M0 |
| Every agent step persisted to Postgres | One `agent_steps` row per LLM or tool call, readable via `/trace` | M5-M6 |
