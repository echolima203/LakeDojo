-- A job can run its steps as they are in Git at that moment, and not as they are in LakeDojo.
ALTER TABLE jobs ADD COLUMN from_git boolean NOT NULL DEFAULT false;
-- For such a run, which commit it was.
ALTER TABLE job_runs ADD COLUMN git_commit text;
