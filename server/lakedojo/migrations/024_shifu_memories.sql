-- What Shifu keeps in mind in every chat. A person confirmed each one. Without a user it holds for
-- everyone, and an admin saved it.
CREATE TABLE shifu_memories (
    id         bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    user_id    bigint REFERENCES users ON DELETE CASCADE,
    text       text NOT NULL,
    updated_by bigint REFERENCES users ON DELETE SET NULL,
    updated_at timestamptz NOT NULL DEFAULT now()
);
CREATE UNIQUE INDEX shifu_memories_text ON shifu_memories (user_id, lower(text)) NULLS NOT DISTINCT;
