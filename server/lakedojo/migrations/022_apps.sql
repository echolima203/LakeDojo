-- The content of an app is JSON with its files. See app_content.py.
ALTER TABLE items DROP CONSTRAINT items_kind_check;
ALTER TABLE items ADD CONSTRAINT items_kind_check CHECK (kind IN ('query', 'notebook', 'dashboard', 'app'));

-- The version of an app that people use, which can be older than what its owner is writing.
CREATE TABLE deployments (
    item_id     bigint PRIMARY KEY REFERENCES items ON DELETE CASCADE,
    -- The app reads tables with the rights of this person.
    user_id     bigint NOT NULL REFERENCES users,
    -- Counts the deployments of this app.
    number      int NOT NULL DEFAULT 1,
    content     text NOT NULL,
    -- What requirements.txt came down to, with versions, addresses and hashes.
    packages    jsonb NOT NULL DEFAULT '[]',
    deployed_at timestamptz NOT NULL DEFAULT now()
);
