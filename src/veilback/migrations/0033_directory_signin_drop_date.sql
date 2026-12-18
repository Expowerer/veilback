-- Migration 0033 (P7). No BEGIN/COMMIT (the applier wraps the file).
-- directory_signin is only a "has this person ever signed in" marker (W6 mismatch list). The per-person first-seen DATE
-- was never read by any code and is a per-person activity trace next to the survey tables, so it is dropped. Presence
-- of the row is the whole marker. Existing rows keep their email only.
ALTER TABLE directory_signin DROP COLUMN first_signin_on;
