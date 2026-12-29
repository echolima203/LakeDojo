-- Whether Shifu may read tables of connected databases, for a person who may use the connection.
ALTER TABLE shifu_settings ADD COLUMN connected boolean NOT NULL DEFAULT true;
