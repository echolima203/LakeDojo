-- Which sites Python in notebooks may call. The list starts empty, so nothing is open until an admin allows it.
CREATE TABLE web_access (
    one boolean PRIMARY KEY DEFAULT true CHECK (one),
    allow text NOT NULL DEFAULT 'listed' CHECK (allow IN ('all', 'listed', 'none')),
    listed text[] NOT NULL DEFAULT '{}'
);
INSERT INTO web_access DEFAULT VALUES;
