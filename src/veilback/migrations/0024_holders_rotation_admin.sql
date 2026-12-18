-- Migration 0024 (holders rotation; RULES K8, U3).
-- No BEGIN/COMMIT (the applier wraps the file in one transaction).
--
-- K8 rotation: verifying a new key no longer retires the old one (revoked_at); it only marks it superseded, so the holder
-- page can still list which open cycle needs which key file. The cycle's wrapped share stays wrapped to the key frozen at
-- launch (K7); the old key FILE is what unlocks it. A "report leak" still revokes every key (revoked_at).
ALTER TABLE holder_key ADD COLUMN superseded_at timestamptz;
DROP INDEX holder_key_one_active;
CREATE UNIQUE INDEX holder_key_one_active ON holder_key (email)
    WHERE verified_at IS NOT NULL AND revoked_at IS NULL AND superseded_at IS NULL;

-- U3: no `surveys_admin` can become a cycle's holder. Checked in the database at the cycle_holder insert,
-- against the synced grant copy the web app already reads (W4, directory_grant). Runs as the inserting role (surveys_web
-- has SELECT on directory_grant). A grant that arrives after launch is a sync-job matter (U3 second half, not here).
CREATE FUNCTION cycle_holder_not_admin() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF EXISTS (SELECT 1 FROM directory_grant WHERE lower(email) = lower(NEW.email) AND scope = 'surveys_admin') THEN
        RAISE EXCEPTION 'a surveys_admin cannot be a key holder (rule U3)' USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END;
$$;
CREATE TRIGGER cycle_holder_not_admin BEFORE INSERT ON cycle_holder
    FOR EACH ROW EXECUTE FUNCTION cycle_holder_not_admin();
