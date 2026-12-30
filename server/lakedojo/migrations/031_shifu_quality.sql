-- Whether an answer was correct, as the person says who asked. Admins see numbers, and the answer itself
-- only when "shared" is true.
CREATE TABLE shifu_ratings (
    question_id bigint PRIMARY KEY REFERENCES questions ON DELETE CASCADE,
    good        boolean NOT NULL,
    note        text NOT NULL DEFAULT '',
    shared      boolean NOT NULL DEFAULT false,
    model       text,
    rated_at    timestamptz NOT NULL DEFAULT now()
);

-- Questions with SQL that an admin approved. "reads" is as in metrics.
CREATE TABLE shifu_examples (
    id         bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    question   text NOT NULL,
    sql        text NOT NULL,
    reads      jsonb NOT NULL,
    updated_by bigint REFERENCES users ON DELETE SET NULL,
    updated_at timestamptz NOT NULL DEFAULT now()
);

-- The 20 questions of shifu_questions.py, each time that an admin asked them.
CREATE TABLE shifu_tests (
    id           bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    user_id      bigint REFERENCES users ON DELETE SET NULL,
    model        text NOT NULL,
    share_values boolean NOT NULL,
    status       text NOT NULL DEFAULT 'running' CHECK (status IN ('running', 'done', 'stopped', 'failed')),
    error        text,
    good         integer NOT NULL DEFAULT 0,
    questions    integer NOT NULL,
    results      jsonb NOT NULL DEFAULT '[]',
    cost         numeric,
    started_at   timestamptz NOT NULL DEFAULT now(),
    ended_at     timestamptz
);
