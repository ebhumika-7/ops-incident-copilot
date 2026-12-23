-- The role agent tools run as. It cannot log in: the app switches to it with SET LOCAL ROLE
-- for the length of one transaction, so a tool can never write or read run and approval data.
DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'copilot_reader') THEN
        CREATE ROLE copilot_reader NOLOGIN;
    END IF;
END
$$;
GRANT copilot_reader TO CURRENT_USER;
GRANT USAGE ON SCHEMA public TO copilot_reader;
GRANT SELECT ON services, log_events, log_templates, metrics, deployments, runbooks
    TO copilot_reader;
