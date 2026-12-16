# Build Log

Newest first: what was built, what was decided, what broke.

**Workflow:** one GitHub issue per milestone (`scripts/create_issues.sh`), one branch and pull
request per milestone, squash-merged. Commit messages follow Conventional Commits (`feat:`, `fix:`,
`docs:`, `test:`, `chore:`).

## 2026-12-15: M0 Foundation

Built
- Repo layout, Docker Compose (Postgres 17 + pgvector, FastAPI), SQL schema, `/health` and
  `/health/db`, CI (ruff + pytest).

Decisions
- D-001: embeddings run locally (fastembed, BAAI/bge-small-en-v1.5, 384 dimensions): no second API
  key and reproducible runs. The schema fixes `vector(384)`; switching models means a migration and
  re-embedding.
- D-002: schema is applied from `db/init` SQL for now (reset with `docker compose down -v`). Move to
  Alembic once the schema starts changing.
- D-003: "hybrid retrieval" means pgvector + Postgres full-text on logs, fused with Reciprocal Rank
  Fusion. Metrics use parameterized SQL.
- D-004: dependencies are added per milestone so every commit stays small and runnable.

Known debt
- The Dockerfile does not enforce the lockfile yet. Switch to `uv sync --locked` once `uv.lock` is
  committed.
- Not yet verified: first `docker compose up` on a clean machine (record the result here).
