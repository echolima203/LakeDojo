-- Company single sign-on. People sign in at the company's own sign-in page, with OpenID Connect.
CREATE TABLE sso (
    one             boolean PRIMARY KEY DEFAULT true CHECK (one),
    -- Only after a test sign-in worked with what is stored here.
    enabled         boolean NOT NULL DEFAULT false,
    issuer          text NOT NULL DEFAULT '',
    client_id       text NOT NULL DEFAULT '',
    client_secret   bytea,
    -- On the button: Sign in with ...
    label           text NOT NULL DEFAULT '',
    -- Which part of what the identity provider says is the person's email address.
    claim           text NOT NULL DEFAULT 'email',
    create_accounts boolean NOT NULL DEFAULT false,
    domains         text[] NOT NULL DEFAULT '{}',
    new_workspace   bigint REFERENCES workspaces ON DELETE SET NULL,
    new_role        text NOT NULL DEFAULT 'viewer' CHECK (new_role IN ('editor', 'viewer')),
    -- Who may still sign in with a password while single sign-on is on.
    passwords       text NOT NULL DEFAULT 'all' CHECK (passwords IN ('all', 'admins')),
    last_test       jsonb
);
INSERT INTO sso DEFAULT VALUES;

-- Someone who only signs in through the company has no password here.
ALTER TABLE users ALTER COLUMN password_hash DROP NOT NULL;
-- Who the person is for the identity provider. It stays the same when an email address gets a new owner.
ALTER TABLE users ADD COLUMN sso_subject text;
CREATE UNIQUE INDEX users_sso_subject ON users (sso_subject);
