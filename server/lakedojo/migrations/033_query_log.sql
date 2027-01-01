-- A log of who ran a query, for admins. The last row here says whether it is on. No row: it is off.
CREATE TABLE query_log_switches (
    id      bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    enabled boolean NOT NULL,
    user_id bigint NOT NULL REFERENCES users,
    at      timestamptz NOT NULL DEFAULT now()
);

-- Apart from runs, which is each person's own history with the SQL in it.
CREATE TABLE query_log (
    id           uuid PRIMARY KEY,
    user_id      bigint NOT NULL REFERENCES users,
    -- The log stays when the workspace or the saved query goes.
    workspace_id bigint REFERENCES workspaces ON DELETE SET NULL,
    -- Where the query came from: see SOURCES in query_log.py.
    source       text NOT NULL,
    status       text NOT NULL DEFAULT 'running' CHECK (status IN ('running', 'done', 'failed', 'stopped')),
    started_at   timestamptz NOT NULL DEFAULT now(),
    seconds      double precision,
    -- Only for a saved query that everyone in the workspace could read when it ran. Null: it was private.
    name         text,
    sql          text
);
CREATE INDEX query_log_started ON query_log (started_at DESC, id DESC);
