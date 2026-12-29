-- Several workspaces. Each has its own members, and its own folders, notebooks, queries, dashboards,
-- apps, jobs, alerts and chats. The catalog is one for all of them, and each schema and connection
-- is open or closed in a workspace.
CREATE TABLE workspaces (
    id           bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    name         text NOT NULL,
    description  text NOT NULL DEFAULT '',
    -- What holds for a schema or a connection that nobody opened or closed here.
    catalog_open boolean NOT NULL DEFAULT true,
    created_at   timestamptz NOT NULL DEFAULT now()
);
CREATE UNIQUE INDEX workspaces_name ON workspaces (lower(name));

-- Everything that was there before goes into this one.
INSERT INTO workspaces (name) VALUES ('Main');

-- 'admin' here is an admin of this workspace only: they choose its members. An admin of LakeDojo
-- (users.role) is in every workspace without a row here.
CREATE TABLE workspace_members (
    workspace_id bigint NOT NULL REFERENCES workspaces ON DELETE CASCADE,
    user_id      bigint NOT NULL REFERENCES users ON DELETE CASCADE,
    role         text NOT NULL CHECK (role IN ('admin', 'editor', 'viewer')),
    PRIMARY KEY (workspace_id, user_id)
);
CREATE INDEX workspace_members_user ON workspace_members (user_id);

INSERT INTO workspace_members
SELECT w.id, u.id, u.role FROM users u, workspaces w WHERE u.role <> 'admin';

-- What someone could do everywhere was their role. Now it only says who is an admin of LakeDojo,
-- and the rest is said per workspace.
ALTER TABLE users DROP CONSTRAINT users_role_check;
UPDATE users SET role = 'member' WHERE role <> 'admin';
ALTER TABLE users ADD CONSTRAINT users_role_check CHECK (role IN ('admin', 'member'));
-- Where the person last worked, to open that again.
ALTER TABLE users ADD COLUMN workspace_id bigint REFERENCES workspaces ON DELETE SET NULL;

-- What a person may do in a workspace: 'admin' for an admin of LakeDojo, otherwise 'editor' or
-- 'viewer'. Nothing for someone who is not in it, or whose account is switched off.
CREATE FUNCTION role_in(workspace bigint, person bigint) RETURNS text
STABLE LANGUAGE sql AS $$
    SELECT CASE WHEN u.role = 'admin' THEN 'admin' WHEN m.role = 'viewer' THEN 'viewer' ELSE 'editor' END
    FROM users u
    JOIN workspaces w ON w.id = workspace
    LEFT JOIN workspace_members m ON m.user_id = u.id AND m.workspace_id = w.id
    WHERE u.id = person AND u.active AND (u.role = 'admin' OR m.user_id IS NOT NULL)
$$;

-- Whether a person may choose the members of a workspace.
CREATE FUNCTION manages(workspace bigint, person bigint) RETURNS boolean
STABLE LANGUAGE sql AS $$
    SELECT coalesce((
        SELECT u.role = 'admin' OR m.role = 'admin'
        FROM users u
        JOIN workspaces w ON w.id = workspace
        LEFT JOIN workspace_members m ON m.user_id = u.id AND m.workspace_id = w.id
        WHERE u.id = person AND u.active AND (u.role = 'admin' OR m.user_id IS NOT NULL)
    ), false)
$$;

-- The exceptions to workspaces.catalog_open.
CREATE TABLE workspace_schemas (
    workspace_id bigint NOT NULL REFERENCES workspaces ON DELETE CASCADE,
    schema_id    bigint NOT NULL REFERENCES schemas ON DELETE CASCADE,
    open         boolean NOT NULL,
    PRIMARY KEY (workspace_id, schema_id)
);
CREATE TABLE workspace_connections (
    workspace_id  bigint NOT NULL REFERENCES workspaces ON DELETE CASCADE,
    connection_id bigint NOT NULL REFERENCES connections ON DELETE CASCADE,
    open          boolean NOT NULL,
    PRIMARY KEY (workspace_id, connection_id)
);

CREATE FUNCTION schema_open_in(workspace bigint, schema bigint) RETURNS boolean
STABLE LANGUAGE sql AS $$
    SELECT coalesce(
        (SELECT open FROM workspace_schemas WHERE workspace_id = workspace AND schema_id = schema),
        (SELECT catalog_open FROM workspaces WHERE id = workspace),
        false)
$$;
CREATE FUNCTION connection_open_in(workspace bigint, connection bigint) RETURNS boolean
STABLE LANGUAGE sql AS $$
    SELECT coalesce(
        (SELECT open FROM workspace_connections WHERE workspace_id = workspace AND connection_id = connection),
        (SELECT catalog_open FROM workspaces WHERE id = workspace),
        false)
$$;

-- What belongs to one workspace. A deleted workspace takes all of it along.
ALTER TABLE folders ADD COLUMN workspace_id bigint REFERENCES workspaces ON DELETE CASCADE;
ALTER TABLE items ADD COLUMN workspace_id bigint REFERENCES workspaces ON DELETE CASCADE;
ALTER TABLE runs ADD COLUMN workspace_id bigint REFERENCES workspaces ON DELETE CASCADE;
ALTER TABLE chats ADD COLUMN workspace_id bigint REFERENCES workspaces ON DELETE CASCADE;
ALTER TABLE jobs ADD COLUMN workspace_id bigint REFERENCES workspaces ON DELETE CASCADE;
ALTER TABLE alerts ADD COLUMN workspace_id bigint REFERENCES workspaces ON DELETE CASCADE;
ALTER TABLE api_tokens ADD COLUMN workspace_id bigint REFERENCES workspaces ON DELETE CASCADE;
UPDATE folders SET workspace_id = (SELECT min(id) FROM workspaces);
UPDATE items SET workspace_id = (SELECT min(id) FROM workspaces);
UPDATE runs SET workspace_id = (SELECT min(id) FROM workspaces);
UPDATE chats SET workspace_id = (SELECT min(id) FROM workspaces);
UPDATE jobs SET workspace_id = (SELECT min(id) FROM workspaces);
UPDATE alerts SET workspace_id = (SELECT min(id) FROM workspaces);
UPDATE api_tokens SET workspace_id = (SELECT min(id) FROM workspaces);
ALTER TABLE folders ALTER COLUMN workspace_id SET NOT NULL;
ALTER TABLE items ALTER COLUMN workspace_id SET NOT NULL;
ALTER TABLE runs ALTER COLUMN workspace_id SET NOT NULL;
ALTER TABLE chats ALTER COLUMN workspace_id SET NOT NULL;
ALTER TABLE jobs ALTER COLUMN workspace_id SET NOT NULL;
ALTER TABLE alerts ALTER COLUMN workspace_id SET NOT NULL;
ALTER TABLE api_tokens ALTER COLUMN workspace_id SET NOT NULL;

-- The same name can be used in each workspace.
ALTER TABLE folders DROP CONSTRAINT folders_owner_id_parent_id_name_key;
ALTER TABLE folders ADD UNIQUE NULLS NOT DISTINCT (workspace_id, owner_id, parent_id, name);
ALTER TABLE api_tokens DROP CONSTRAINT api_tokens_user_id_name_key;
ALTER TABLE api_tokens ADD UNIQUE (workspace_id, user_id, name);

CREATE INDEX items_workspace ON items (workspace_id, owner_id);
CREATE INDEX runs_workspace ON runs (workspace_id, user_id, started_at DESC);
CREATE INDEX chats_workspace ON chats (workspace_id, user_id, updated_at DESC);
CREATE INDEX jobs_workspace ON jobs (workspace_id, owner_id);
CREATE INDEX alerts_workspace ON alerts (workspace_id, owner_id);

-- A message about a job or an alert says where it is. Null: about LakeDojo as a whole.
ALTER TABLE notices ADD COLUMN workspace_id bigint REFERENCES workspaces ON DELETE CASCADE;
UPDATE notices SET workspace_id = (SELECT min(id) FROM workspaces);

-- Costs can be seen per workspace. They stay when the workspace goes.
ALTER TABLE shifu_usage ADD COLUMN workspace_id bigint REFERENCES workspaces ON DELETE SET NULL;
ALTER TABLE ai_usage ADD COLUMN workspace_id bigint REFERENCES workspaces ON DELETE SET NULL;
UPDATE shifu_usage SET workspace_id = (SELECT min(id) FROM workspaces);
UPDATE ai_usage SET workspace_id = (SELECT min(id) FROM workspaces);
