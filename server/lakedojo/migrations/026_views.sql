-- A view is a SELECT with a name. It runs each time it is read, with the rights of the person who made it.
CREATE TABLE views (
    schema_id  bigint NOT NULL REFERENCES schemas,
    name       text NOT NULL,
    sql        text NOT NULL,
    names      text[] NOT NULL DEFAULT '{}', -- of the columns, when CREATE VIEW gave them
    columns    jsonb NOT NULL,
    maker_id   bigint NOT NULL REFERENCES users,
    changed_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (schema_id, name)
);
