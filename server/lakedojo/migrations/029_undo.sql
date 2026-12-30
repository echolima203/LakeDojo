-- What was deleted waits in the trash for some time, and the earlier texts of an item are kept.
ALTER TABLE items ADD COLUMN deleted_at timestamptz;
ALTER TABLE items ADD COLUMN deleted_by bigint REFERENCES users ON DELETE SET NULL;
CREATE INDEX items_trash ON items (deleted_at) WHERE deleted_at IS NOT NULL;

-- A row can stand for a few changes by the same person shortly after each other, because the page
-- saves while people type. The newest row is the text as it is now.
CREATE TABLE item_versions (
    item_id  bigint NOT NULL REFERENCES items ON DELETE CASCADE,
    version  integer NOT NULL,
    content  text NOT NULL,
    user_id  bigint REFERENCES users ON DELETE SET NULL,
    began_at timestamptz NOT NULL DEFAULT now(),
    saved_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (item_id, version)
);

-- A table in the trash is still in the storage, in the same schema and with its earlier versions, under
-- a name that only LakeDojo uses: 0trash_ and this id. table_notes and table_versions go along.
CREATE TABLE table_trash (
    id         bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    schema_id  bigint NOT NULL REFERENCES schemas,
    name       text NOT NULL,
    -- For a view: the row that it had in "views".
    view       jsonb,
    deleted_by bigint REFERENCES users ON DELETE SET NULL,
    deleted_at timestamptz NOT NULL DEFAULT now()
);
