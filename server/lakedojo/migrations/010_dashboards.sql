-- The content of a dashboard is JSON. See dashboard_content.py.
ALTER TABLE items DROP CONSTRAINT items_kind_check;
ALTER TABLE items ADD CONSTRAINT items_kind_check CHECK (kind IN ('query', 'notebook', 'dashboard'));

-- What the queries of dashboards answered, so that a dashboard opens fast. Everyone who may
-- use the tables of a query gets the same answer.
CREATE TABLE dashboard_results (
    item_id  bigint NOT NULL REFERENCES items ON DELETE CASCADE,
    -- A hash of the SQL and the values of its filters.
    key      text NOT NULL,
    result   jsonb NOT NULL,
    saved_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (item_id, key)
);
