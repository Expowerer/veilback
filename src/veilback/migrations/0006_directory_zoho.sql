-- surveys database, migration 0006 (RULES W6; roles table).
-- No BEGIN/COMMIT (the applier wraps the file in one transaction).

-- First sign-in marker. Independent of `directory` (which is replace-all each hour), so a person keeps the
-- marker across syncs. The email only, no timestamp beyond the day-level first-seen date (no tracking of
-- sign-in habits).
CREATE TABLE directory_signin (
    work_email text PRIMARY KEY,
    first_signin_on date NOT NULL DEFAULT current_date
);

-- W6 mismatch list: active in Zoho, never signed in to surveys. Rewritten by every directory sync.
CREATE TABLE directory_mismatch (
    work_email   text PRIMARY KEY,
    display_name text NOT NULL,
    reason       text NOT NULL CHECK (reason IN ('never_signed_in'))
);

-- web: writes the marker at sign-in (INSERT ... ON CONFLICT DO NOTHING needs INSERT only), reads the list for
-- the HR screen. sync: reads the marker, replaces the list.
GRANT INSERT ON directory_signin TO surveys_web;
GRANT SELECT ON directory_mismatch TO surveys_web;
GRANT SELECT ON directory_signin TO surveys_sync;
GRANT SELECT, INSERT, UPDATE, DELETE ON directory_mismatch TO surveys_sync;
