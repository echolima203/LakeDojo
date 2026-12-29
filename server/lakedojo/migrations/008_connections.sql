-- Other databases that LakeDojo may read. Admins make them, and choose who may use them.
CREATE TABLE connections (
    id         bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    name       text NOT NULL UNIQUE,
    kind       text NOT NULL,
    host       text NOT NULL,
    port       integer NOT NULL,
    database   text NOT NULL,
    username   text NOT NULL,
    -- Encrypted with a key that is not in this database. See vault.py.
    password   bytea NOT NULL,
    encryption text NOT NULL CHECK (encryption IN ('verified', 'required', 'none')),
    owner_id   bigint NOT NULL REFERENCES users,
    everyone   text CHECK (everyone = 'read'),
    created_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE connection_access (
    connection_id bigint NOT NULL REFERENCES connections ON DELETE CASCADE,
    user_id       bigint NOT NULL REFERENCES users ON DELETE CASCADE,
    level         text NOT NULL CHECK (level = 'read'),
    PRIMARY KEY (connection_id, user_id)
);
