-- The owner of a dashboard can let people see it with the owner's access to tables. That counts for the
-- SQL that the owner approved, one sha256 for each text, so nobody else can read through it with other SQL.
CREATE TABLE dashboard_sharing (
    item_id  bigint PRIMARY KEY REFERENCES items ON DELETE CASCADE,
    owner_id bigint NOT NULL REFERENCES users ON DELETE CASCADE,
    approved text[] NOT NULL
);

-- A dashboard that goes out by email on a schedule.
CREATE TABLE dashboard_mails (
    item_id     bigint PRIMARY KEY REFERENCES items ON DELETE CASCADE,
    schedule    jsonb NOT NULL,
    zone        text NOT NULL,
    paused      boolean NOT NULL DEFAULT false,
    next_run_at timestamptz NOT NULL,
    sent_at     timestamptz,
    problem     text
);
CREATE TABLE dashboard_mail_people (
    item_id bigint NOT NULL REFERENCES dashboard_mails ON DELETE CASCADE,
    user_id bigint NOT NULL REFERENCES users ON DELETE CASCADE,
    PRIMARY KEY (item_id, user_id)
);
