-- Logs are near-duplicates of a few hundred message shapes. Embedding one row per shape
-- ("template") instead of one per event is far cheaper and stops search results from being
-- ten copies of the same line. Exact values (order ids, IPs) stay searchable through
-- log_events.message_tsv.

CREATE TABLE log_templates (
    id         bigserial PRIMARY KEY,
    service    text NOT NULL REFERENCES services (name) ON DELETE CASCADE,
    template   text NOT NULL,
    embedding  vector(384) NOT NULL,  -- BAAI/bge-small-en-v1.5
    UNIQUE (service, template)
);
CREATE INDEX log_templates_embedding_idx
    ON log_templates USING hnsw (embedding vector_cosine_ops);

DROP INDEX log_events_embedding_idx;
ALTER TABLE log_events DROP COLUMN embedding;
ALTER TABLE log_events
    ADD COLUMN template_id bigint REFERENCES log_templates (id) ON DELETE SET NULL;
CREATE INDEX log_events_template_ts_idx ON log_events (template_id, ts);
CREATE INDEX log_events_ts_idx ON log_events (ts);
