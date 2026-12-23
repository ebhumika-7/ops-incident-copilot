ALTER TABLE agent_runs ADD COLUMN error text;

-- One plan, and so one decision, per run.
DROP INDEX approvals_run_idx;
CREATE UNIQUE INDEX approvals_run_idx ON approvals (run_id);

-- An incident can only have one run in progress.
CREATE UNIQUE INDEX agent_runs_active_idx ON agent_runs (incident_id)
    WHERE status IN ('running', 'awaiting_approval');
