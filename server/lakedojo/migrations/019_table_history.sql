-- Who made a version of a table, and how. The versions themselves are in the storage.
CREATE TABLE table_versions (
    schema_id  bigint NOT NULL REFERENCES schemas ON DELETE CASCADE,
    table_name text NOT NULL,
    version    text NOT NULL,
    -- The version that was there before. One change can make a few versions, and only the last counts.
    before     text NOT NULL,
    user_id    bigint REFERENCES users ON DELETE SET NULL,
    action     text NOT NULL,
    -- For "restore", the moment of the version that came back.
    detail     timestamptz,
    PRIMARY KEY (schema_id, table_name, version)
);

CREATE TABLE history_settings (
    one       boolean PRIMARY KEY DEFAULT true CHECK (one),
    -- Older versions are deleted. Empty keeps all of them.
    keep_days integer CHECK (keep_days BETWEEN 1 AND 3650),
    tidied_at timestamptz
);
INSERT INTO history_settings DEFAULT VALUES;
