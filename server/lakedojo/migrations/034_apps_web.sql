-- Which sites apps may use. This list starts empty too, whatever notebooks may do.
ALTER TABLE web_access
    ADD apps_allow text NOT NULL DEFAULT 'listed' CHECK (apps_allow IN ('all', 'listed', 'none')),
    ADD apps_listed text[] NOT NULL DEFAULT '{}';
