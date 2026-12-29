-- One row: how this installation uses the Claude API.
CREATE TABLE shifu_settings (
    only_row     boolean PRIMARY KEY DEFAULT true CHECK (only_row),
    api_key      text,
    model        text NOT NULL,
    -- Off: Claude gets the names of tables and columns, but no values from the tables.
    share_values boolean NOT NULL DEFAULT false
);

-- Chats are private. Nobody else can open them, admins included.
CREATE TABLE chats (
    id         bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    user_id    bigint NOT NULL REFERENCES users ON DELETE CASCADE,
    title      text NOT NULL,
    -- [["schema", "table"]], or empty for every table the person can read
    tables     jsonb NOT NULL DEFAULT '[]',
    updated_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX chats_user ON chats (user_id, updated_at DESC);

CREATE TABLE questions (
    id            bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    chat_id       bigint NOT NULL REFERENCES chats ON DELETE CASCADE,
    question      text NOT NULL,
    -- {"language", "source", "before", "error"}, when asked from an editor
    code          jsonb,
    status        text NOT NULL DEFAULT 'running' CHECK (status IN ('running', 'done', 'failed', 'stopped')),
    -- What the page shows, and what Claude needs to remember
    events        jsonb NOT NULL DEFAULT '[]',
    messages      jsonb NOT NULL DEFAULT '[]',
    shared_values boolean NOT NULL,
    input_tokens  bigint NOT NULL DEFAULT 0,
    output_tokens bigint NOT NULL DEFAULT 0,
    asked_at      timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX questions_chat ON questions (chat_id, id);
CREATE INDEX questions_asked ON questions (asked_at);
