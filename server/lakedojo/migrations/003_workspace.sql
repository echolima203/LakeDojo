-- What people keep in their workspace. Folders are personal: a shared item
-- stays in its owner's folder and shows up under "Shared with me" for others.
CREATE TABLE folders (
    id        bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    owner_id  bigint NOT NULL REFERENCES users,
    parent_id bigint REFERENCES folders,
    name      text NOT NULL,
    UNIQUE NULLS NOT DISTINCT (owner_id, parent_id, name)
);

CREATE TABLE items (
    id         bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    kind       text NOT NULL CHECK (kind IN ('query')),
    owner_id   bigint NOT NULL REFERENCES users,
    folder_id  bigint REFERENCES folders,
    name       text NOT NULL,
    content    text NOT NULL,
    everyone   text CHECK (everyone IN ('read', 'write')),
    -- Goes up with every change, so two people can't overwrite each other unnoticed.
    version    integer NOT NULL DEFAULT 1,
    updated_by bigint NOT NULL REFERENCES users,
    updated_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX items_owner ON items (owner_id);

CREATE TABLE item_access (
    item_id bigint NOT NULL REFERENCES items ON DELETE CASCADE,
    user_id bigint NOT NULL REFERENCES users ON DELETE CASCADE,
    level   text NOT NULL CHECK (level IN ('read', 'write')),
    PRIMARY KEY (item_id, user_id)
);

CREATE TABLE item_marks (
    item_id   bigint NOT NULL REFERENCES items ON DELETE CASCADE,
    user_id   bigint NOT NULL REFERENCES users ON DELETE CASCADE,
    favorite  boolean NOT NULL DEFAULT false,
    opened_at timestamptz,
    PRIMARY KEY (item_id, user_id)
);

CREATE TABLE runs (
    id         uuid PRIMARY KEY,
    user_id    bigint NOT NULL REFERENCES users,
    -- Set only when the saved text was run as it is.
    item_id    bigint REFERENCES items ON DELETE SET NULL,
    sql        text NOT NULL,
    status     text NOT NULL DEFAULT 'running' CHECK (status IN ('running', 'done', 'failed', 'stopped')),
    error      text,
    row_count  bigint,
    started_at timestamptz NOT NULL DEFAULT now(),
    seconds    double precision
);
CREATE INDEX runs_user ON runs (user_id, started_at DESC);
CREATE INDEX runs_item ON runs (item_id, started_at DESC);
