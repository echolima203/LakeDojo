-- What LakeDojo tells someone, such as a job that failed. It is always here, and can also go out by
-- email and to channels.
CREATE TABLE notices (
    id         bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    user_id    bigint NOT NULL REFERENCES users ON DELETE CASCADE,
    title      text NOT NULL,
    text       text NOT NULL,
    -- The page in LakeDojo that it is about.
    path       text NOT NULL,
    good       boolean NOT NULL DEFAULT false,
    created_at timestamptz NOT NULL DEFAULT now(),
    seen       boolean NOT NULL DEFAULT false
);
CREATE INDEX notices_user ON notices (user_id, id DESC);

-- The mail server of the organization. No row: LakeDojo sends no email.
CREATE TABLE mail_settings (
    one        boolean PRIMARY KEY DEFAULT true CHECK (one),
    host       text NOT NULL,
    port       integer NOT NULL,
    encryption text NOT NULL CHECK (encryption IN ('starttls', 'tls', 'none')),
    username   text NOT NULL,
    password   bytea, -- encrypted
    sender     text NOT NULL,
    problem    text
);

-- Where people reach LakeDojo, for the links in what goes out.
CREATE TABLE own_address (
    one     boolean PRIMARY KEY DEFAULT true CHECK (one),
    address text NOT NULL
);

-- A channel in Slack or Teams, or another service that takes JSON.
CREATE TABLE channels (
    id      bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    name    text NOT NULL UNIQUE,
    kind    text NOT NULL CHECK (kind IN ('slack', 'teams', 'other')),
    -- Encrypted, because everyone who knows it can write there.
    address bytea NOT NULL,
    problem text
);

-- {"mail": also by email, "channels": [ids], "good": also when it goes well}
ALTER TABLE jobs ADD COLUMN notify jsonb NOT NULL DEFAULT '{"mail": true, "channels": [], "good": false}';

-- Looks at a number on a schedule, with the rights of its owner.
CREATE TABLE alerts (
    id          bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    owner_id    bigint NOT NULL REFERENCES users ON DELETE CASCADE,
    name        text NOT NULL,
    sql         text NOT NULL,
    -- Empty for the first column of the first row.
    column_name text NOT NULL,
    compare     text NOT NULL CHECK (compare IN ('above', 'below', 'equal', 'different')),
    threshold   text NOT NULL,
    schedule    jsonb NOT NULL,
    zone        text NOT NULL,
    paused      boolean NOT NULL DEFAULT false,
    next_run_at timestamptz,
    notify      jsonb NOT NULL,
    -- One more after each change, so that a check of the old alert doesn't count for the new one.
    version     integer NOT NULL DEFAULT 1,
    state       text NOT NULL DEFAULT 'new' CHECK (state IN ('new', 'fine', 'raised', 'failed')),
    created_at  timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX alerts_owner ON alerts (owner_id);
CREATE INDEX alerts_next ON alerts (next_run_at) WHERE NOT paused;

CREATE TABLE alert_checks (
    id         bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    alert_id   bigint NOT NULL REFERENCES alerts ON DELETE CASCADE,
    state      text NOT NULL,
    value      text,
    error      text,
    created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX alert_checks_alert ON alert_checks (alert_id, id DESC);
