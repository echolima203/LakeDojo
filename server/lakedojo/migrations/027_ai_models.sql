-- The AI models that people may use in SQL and Python, with ai_query. Empty until an admin adds one.
CREATE TABLE ai_models (
    id       bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    -- What people write in ai_query
    name     text NOT NULL UNIQUE,
    service  text NOT NULL CHECK (service IN ('claude', 'other')),
    -- Null for Claude
    address  text,
    model    text NOT NULL,
    -- Encrypted. Null when the service needs no key, such as a model on your own computer.
    key      bytea,
    added_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE ai_settings (
    one       boolean PRIMARY KEY DEFAULT true CHECK (one),
    -- Up to this many questions, LakeDojo doesn't ask the person first.
    ask_above integer NOT NULL DEFAULT 20 CHECK (ask_above >= 0),
    -- The most for one query or one cell, also in a job.
    at_most   integer NOT NULL DEFAULT 1000 CHECK (at_most >= 1)
);
INSERT INTO ai_settings DEFAULT VALUES;

-- One row for each question to a model. Nothing of what was asked or answered.
CREATE TABLE ai_usage (
    id                 bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    user_id            bigint REFERENCES users ON DELETE SET NULL,
    model              text NOT NULL,
    input_tokens       bigint NOT NULL,
    cache_read_tokens  bigint NOT NULL,
    cache_write_tokens bigint NOT NULL,
    output_tokens      bigint NOT NULL,
    -- US dollars, at the list prices of that moment. Null: not known.
    cost               numeric(14, 8),
    used_at            timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX ai_usage_used ON ai_usage (used_at);
