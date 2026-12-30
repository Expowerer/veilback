-- Migration 0280 (directory: the job title, shown on «Співробітники»). No BEGIN/COMMIT (the applier wraps the file).

-- From the HR system's record. NULL: the source says nothing, or the person was added by hand.
ALTER TABLE directory
    ADD COLUMN job_title text CHECK (length(job_title) BETWEEN 1 AND 200);
