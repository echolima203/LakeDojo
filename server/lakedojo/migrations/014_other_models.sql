-- Shifu can use another AI model than Claude, through an address that works like OpenAI's.
-- The settings of both stay, so that an admin can switch back.
ALTER TABLE shifu_settings
    ADD COLUMN service text NOT NULL DEFAULT 'claude' CHECK (service IN ('claude', 'other')),
    ADD COLUMN other_address text,
    ADD COLUMN other_model text,
    -- Encrypted. Null when the service needs no key, such as a model on your own computer.
    ADD COLUMN other_key bytea,
    ADD COLUMN other_images boolean NOT NULL DEFAULT false;

-- LakeDojo doesn't know what other services charge. Null: not known.
ALTER TABLE shifu_usage ALTER COLUMN cost DROP NOT NULL;
