-- What people may add to their notebooks with %pip install.
CREATE TABLE package_settings (
    one boolean PRIMARY KEY DEFAULT true CHECK (one),
    allow text NOT NULL DEFAULT 'all' CHECK (allow IN ('all', 'listed', 'none')),
    listed text[] NOT NULL DEFAULT '{}'
);
INSERT INTO package_settings DEFAULT VALUES;
