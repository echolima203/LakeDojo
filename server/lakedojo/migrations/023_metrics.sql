-- How a number is calculated here, so that everyone and Shifu get the same one. Admins look after them.
CREATE TABLE metrics (
    id         bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    name       text NOT NULL,
    -- Other names for it, such as "turnover", with commas between them.
    also       text NOT NULL,
    meaning    text NOT NULL,
    sql        text NOT NULL,
    -- What the SQL reads: [schema, table], [connection, schema, table], or [connection] for a query
    -- that goes to it as a whole. Only people who can read all of it see the metric.
    reads      jsonb NOT NULL,
    updated_by bigint REFERENCES users ON DELETE SET NULL,
    updated_at timestamptz NOT NULL DEFAULT now()
);
CREATE UNIQUE INDEX metrics_name ON metrics (lower(name));
