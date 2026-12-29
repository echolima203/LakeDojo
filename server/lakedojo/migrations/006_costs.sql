-- What each request to the Claude API used. It is kept apart from the chats, because deleting
-- a chat doesn't undo its costs, and it holds nothing of what was asked or answered.
CREATE TABLE shifu_usage (
    id                 bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    user_id            bigint REFERENCES users ON DELETE SET NULL,
    -- Only to count questions. The question may be gone.
    question_id        bigint NOT NULL,
    model              text NOT NULL,
    input_tokens       bigint NOT NULL,
    cache_read_tokens  bigint NOT NULL,
    cache_write_tokens bigint NOT NULL,
    output_tokens      bigint NOT NULL,
    -- US dollars, at the list prices of that moment
    cost               numeric(14, 8) NOT NULL,
    used_at            timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX shifu_usage_used ON shifu_usage (used_at);
