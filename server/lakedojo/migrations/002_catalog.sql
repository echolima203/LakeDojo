-- Tables themselves live in the Iceberg catalog. Postgres holds who may use them
-- and what people wrote about them.
CREATE TABLE schemas (
    id          bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    name        text NOT NULL UNIQUE,
    description text NOT NULL DEFAULT '',
    owner_id    bigint NOT NULL REFERENCES users,
    -- What everyone who can sign in may do; NULL means nothing.
    everyone    text CHECK (everyone IN ('read', 'write')),
    created_at  timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE schema_access (
    schema_id bigint NOT NULL REFERENCES schemas ON DELETE CASCADE,
    user_id   bigint NOT NULL REFERENCES users ON DELETE CASCADE,
    level     text NOT NULL CHECK (level IN ('read', 'write')),
    PRIMARY KEY (schema_id, user_id)
);

CREATE TABLE table_notes (
    schema_id   bigint NOT NULL REFERENCES schemas ON DELETE CASCADE,
    table_name  text NOT NULL,
    description text NOT NULL,
    PRIMARY KEY (schema_id, table_name)
);

CREATE TABLE files (
    id          uuid PRIMARY KEY,
    schema_id   bigint NOT NULL REFERENCES schemas,
    name        text NOT NULL,
    size        bigint NOT NULL,
    uploaded_by bigint NOT NULL REFERENCES users,
    uploaded_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (schema_id, name)
);
