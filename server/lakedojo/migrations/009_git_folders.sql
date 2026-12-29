-- A folder of someone's workspace that follows a branch of a Git repository.
CREATE TABLE git_folders (
    folder_id bigint PRIMARY KEY REFERENCES folders ON DELETE CASCADE,
    url       text NOT NULL,
    branch    text NOT NULL,
    -- Encrypted with a key that is not in this database. See vault.py.
    token     bytea,
    -- The commit that the folder was last the same as. Null when the branch has none yet.
    head      text
);

-- The queries and notebooks in that commit. What differs from this was changed in LakeDojo.
CREATE TABLE git_files (
    folder_id bigint NOT NULL REFERENCES git_folders ON DELETE CASCADE,
    path      text NOT NULL,
    -- Null when it was deleted in LakeDojo.
    item_id   bigint REFERENCES items ON DELETE SET NULL,
    -- What Git calls this content.
    blob      text NOT NULL,
    -- The hash of the item as a file, when it had this content. Other tools write the same
    -- notebook in another way, so this can't be compared with "blob".
    item_hash text NOT NULL,
    PRIMARY KEY (folder_id, path)
);
