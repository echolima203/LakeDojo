-- Files that people attach to a question for Shifu. They are as private as the chat, and go with it.
CREATE TABLE chat_files (
    id          uuid PRIMARY KEY,
    user_id     bigint NOT NULL REFERENCES users ON DELETE CASCADE,
    -- Null until the question is asked. Files that were never sent are deleted after a day.
    question_id bigint REFERENCES questions ON DELETE CASCADE,
    name        text NOT NULL,
    media_type  text NOT NULL,
    size        bigint NOT NULL,
    content     bytea NOT NULL,
    added_at    timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX chat_files_question ON chat_files (question_id);
CREATE INDEX chat_files_user ON chat_files (user_id);

ALTER TABLE shifu_settings ADD COLUMN files boolean NOT NULL DEFAULT true;
