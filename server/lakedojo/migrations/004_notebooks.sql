-- The content of a notebook is JSON: {"cells": [{"id", "type", "source", "name"}]}
ALTER TABLE items DROP CONSTRAINT items_kind_check;
ALTER TABLE items ADD CONSTRAINT items_kind_check CHECK (kind IN ('query', 'notebook'));

-- What each cell last showed. Results are kept per person: they can hold data that
-- other people with the same notebook may not see.
CREATE TABLE cell_results (
    item_id     bigint NOT NULL REFERENCES items ON DELETE CASCADE,
    user_id     bigint NOT NULL REFERENCES users ON DELETE CASCADE,
    cell_id     text NOT NULL,
    status      text NOT NULL,
    seconds     double precision NOT NULL,
    outputs     jsonb NOT NULL,
    finished_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (item_id, user_id, cell_id)
);
