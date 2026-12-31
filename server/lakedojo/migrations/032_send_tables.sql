-- A connection that may write, and only in these schemas. Null: it only reads. That is chosen when it is
-- made, so no connection from before can write.
ALTER TABLE connections ADD COLUMN write_schemas text[]
    CHECK (write_schemas IS NULL OR (cardinality(write_schemas) > 0 AND kind IN ('postgresql', 'supabase')));

-- A step of a job that sends a table to such a connection:
-- {"from_schema", "from_table", "to_schema", "to_table", "mode", "key"}. See sending.py.
ALTER TABLE job_steps ADD COLUMN send jsonb;
-- Null for a step with send: the connection was deleted.
ALTER TABLE job_steps ADD COLUMN connection_id bigint REFERENCES connections ON DELETE SET NULL;
-- Stays when the run no longer keeps what it showed.
ALTER TABLE job_run_steps ADD COLUMN rows_sent bigint;
