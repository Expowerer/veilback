-- surveys database, migration 0002 (RULES W4, G5).
-- No BEGIN/COMMIT (the applier wraps the file in one transaction).

-- W4: the `surveys_*` rows of the host's grants store, copied here by the sync job
-- (surveys_sync). The web role reads only this copy; a grant or revoke takes effect at the next sync.
CREATE TABLE directory_grant (
    email text NOT NULL,
    scope text NOT NULL CHECK (scope LIKE 'surveys\_%'),
    PRIMARY KEY (email, scope)
);

-- G5: progress flag, yes/no. Deliberately NO timestamp column (a "done at" time would help link a
-- reviewer to a submission written in the same shuffled batch).
ALTER TABLE participant ADD COLUMN done boolean NOT NULL DEFAULT false;

GRANT SELECT ON directory_grant TO surveys_web;
GRANT SELECT, INSERT, UPDATE, DELETE ON directory_grant TO surveys_sync;
