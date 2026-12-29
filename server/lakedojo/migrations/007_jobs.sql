-- A job runs saved queries and notebooks one after another, with the rights of its owner.
CREATE TABLE jobs (
    id          bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    owner_id    bigint NOT NULL REFERENCES users ON DELETE CASCADE,
    name        text NOT NULL,
    -- {"every": "hour", "minute"}, {"every": "day", "time"}, {"every": "week", "time", "days"} or
    -- {"every": "month", "time", "day"}. Null: it only runs when the owner starts it.
    schedule    jsonb,
    zone        text NOT NULL,
    paused      boolean NOT NULL DEFAULT false,
    next_run_at timestamptz,
    created_at  timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX jobs_owner ON jobs (owner_id);
CREATE INDEX jobs_next ON jobs (next_run_at) WHERE NOT paused;

CREATE TABLE job_steps (
    job_id   bigint NOT NULL REFERENCES jobs ON DELETE CASCADE,
    position integer NOT NULL,
    -- Null when it was deleted from the workspace.
    item_id  bigint REFERENCES items ON DELETE SET NULL,
    name     text NOT NULL,
    -- What the owner of the job last agreed to run. See jobs.py.
    version  integer NOT NULL,
    PRIMARY KEY (job_id, position)
);

CREATE TABLE job_runs (
    id          uuid PRIMARY KEY,
    job_id      bigint NOT NULL REFERENCES jobs ON DELETE CASCADE,
    scheduled   boolean NOT NULL,
    status      text NOT NULL CHECK (status IN ('waiting', 'running', 'done', 'failed', 'stopped', 'skipped')),
    error       text,
    created_at  timestamptz NOT NULL DEFAULT now(),
    seconds     double precision
);
CREATE INDEX job_runs_job ON job_runs (job_id, created_at DESC);
-- A job never runs twice at the same time.
CREATE UNIQUE INDEX job_runs_one ON job_runs (job_id) WHERE status IN ('waiting', 'running');

CREATE TABLE job_run_steps (
    run_id   uuid NOT NULL REFERENCES job_runs ON DELETE CASCADE,
    position integer NOT NULL,
    kind     text NOT NULL,
    name     text NOT NULL,
    status   text NOT NULL,
    error    text,
    seconds  double precision,
    -- What it showed: [{"type", "source", "status", "seconds", "outputs"}], one for each cell or query.
    cells    jsonb NOT NULL DEFAULT '[]',
    PRIMARY KEY (run_id, position)
);
