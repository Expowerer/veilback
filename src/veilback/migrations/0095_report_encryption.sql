-- Migration 0095: finished 360 reports are encrypted in the database. No BEGIN/COMMIT (the applier wraps the file).
--
-- report / report_version: payload, calibrated and calibration_reason, and report_potential.potential, hold an
-- encrypted envelope (veilback/core/report_crypto.py); the key is outside the database. SQL cannot encrypt without the
-- key, so the existing test reports are deleted here. A report of a cycle launched as real is never deleted: the
-- migration refuses instead.
DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM report r JOIN cycle c ON c.id = r.cycle_id WHERE c.real_run) THEN
        RAISE EXCEPTION 'reports of a real cycle exist: they cannot be encrypted here and are not deleted';
    END IF;
END $$;

ALTER TABLE report_version DISABLE TRIGGER USER;
DELETE FROM report_version;
ALTER TABLE report_version ENABLE TRIGGER USER;
DELETE FROM report;  -- report_potential and report_share rows go with their report (ON DELETE CASCADE)

-- The old checks compare numbers and text; the value is now ciphertext. The range 1..5 moves to the web code.
DO $$
DECLARE
    spec record;
BEGIN
    FOR spec IN SELECT c.conrelid::regclass AS tab, c.conname FROM pg_constraint c
         WHERE c.contype = 'c' AND c.conrelid IN ('report'::regclass, 'report_version'::regclass, 'report_potential'::regclass)
           AND EXISTS (SELECT 1 FROM pg_attribute a WHERE a.attrelid = c.conrelid AND a.attnum = ANY (c.conkey)
                        AND a.attname IN ('calibrated', 'calibration_reason', 'potential')) LOOP
        EXECUTE format('ALTER TABLE %s DROP CONSTRAINT %I', spec.tab, spec.conname);
    END LOOP;
END $$;

ALTER TABLE report ALTER COLUMN calibrated TYPE jsonb USING NULL, ALTER COLUMN calibration_reason TYPE jsonb USING NULL;
ALTER TABLE report_version ALTER COLUMN calibrated TYPE jsonb USING NULL,
    ALTER COLUMN calibration_reason TYPE jsonb USING NULL;
ALTER TABLE report_potential ALTER COLUMN potential TYPE jsonb USING NULL;

-- The database refuses plain text from a writer that forgot to encrypt. (It cannot tell a real envelope from a fake
-- one: a shape check, not a proof.)
CREATE FUNCTION report_is_sealed(v jsonb) RETURNS boolean LANGUAGE sql IMMUTABLE AS $$
    SELECT CASE WHEN v IS NULL THEN true
                WHEN jsonb_typeof(v) <> 'object' THEN false
                ELSE (v - ARRAY['v', 'n', 'ct']) = '{}'::jsonb
                     AND coalesce(v ->> 'v' = '1', false)
                     AND coalesce(v ->> 'n' ~ '^[A-Za-z0-9+/]{16}$', false)
                     AND coalesce(v ->> 'ct' ~ '^[A-Za-z0-9+/]{22,}={0,2}$', false) END
$$;
ALTER TABLE report ADD CONSTRAINT report_sealed CHECK (
    report_is_sealed(payload) AND report_is_sealed(calibrated) AND report_is_sealed(calibration_reason));
ALTER TABLE report ADD CONSTRAINT report_calibrated_has_reason CHECK (calibrated IS NULL OR calibration_reason IS NOT NULL);
ALTER TABLE report_version ADD CONSTRAINT report_version_sealed CHECK (
    report_is_sealed(payload) AND report_is_sealed(calibrated) AND report_is_sealed(calibration_reason));
ALTER TABLE report_potential ADD CONSTRAINT report_potential_sealed CHECK (report_is_sealed(potential));

-- One data key per cycle, wrapped to the deployment's report key (`kid` = fingerprint of its public half).
CREATE TABLE cycle_report_key (
    cycle_id uuid PRIMARY KEY REFERENCES cycle (id) ON DELETE CASCADE,
    kid      text  NOT NULL,
    wrapped  bytea NOT NULL
);
GRANT SELECT ON cycle_report_key TO surveys_web;
GRANT SELECT, INSERT ON cycle_report_key TO surveys_aggregate;
GRANT SELECT (cycle_id), DELETE ON cycle_report_key TO surveys_retention;

-- The web app's proof, written at every start, that it holds the private half of `kid`. The aggregate job refuses to
-- destroy answers for a key that the web app did not start with last.
CREATE TABLE report_key_registry (
    kid         text PRIMARY KEY,
    verified_at timestamptz NOT NULL DEFAULT now()
);
GRANT SELECT, INSERT, UPDATE ON report_key_registry TO surveys_web;
GRANT SELECT ON report_key_registry TO surveys_aggregate;
