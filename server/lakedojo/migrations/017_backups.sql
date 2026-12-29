-- A backup by itself, every night.
CREATE TABLE backup_settings (
    one      boolean PRIMARY KEY DEFAULT true CHECK (one),
    daily    boolean NOT NULL DEFAULT false,
    -- How many of the daily ones to keep.
    keep     integer NOT NULL DEFAULT 7 CHECK (keep BETWEEN 1 AND 365),
    zone     text NOT NULL DEFAULT 'UTC',
    -- Encrypted. With it, a backup can bring its passwords and keys to another computer.
    password bytea
);
INSERT INTO backup_settings DEFAULT VALUES;

-- The key for Claude was readable here, and so it would be in every backup. LakeDojo encrypts it at
-- the next start, and then empties api_key.
ALTER TABLE shifu_settings ADD COLUMN claude_key bytea;
