-- Migration 0067 (export of a 360 report). No BEGIN/COMMIT (the applier wraps the file).
--
-- Its own audit action (names only, no person): `report_export`, instead of the pulse wave's `pulse_export`. The list is
-- read from the live constraint and extended, like 0055, so the order of the lanes' migrations does not matter.
DO $$
DECLARE
    def text;
    newdef text;
BEGIN
    SELECT pg_get_constraintdef(oid) INTO def FROM pg_constraint
     WHERE conname = 'cycle_audit_action_check' AND conrelid = 'cycle_audit'::regclass;
    newdef := regexp_replace(def, '\]\)\)\)\s*$', ', ''report_export''::text])))');
    IF def IS NULL OR newdef = def THEN
        RAISE EXCEPTION 'cycle_audit_action_check has an unexpected shape: %', def;
    END IF;
    ALTER TABLE cycle_audit DROP CONSTRAINT cycle_audit_action_check;
    EXECUTE 'ALTER TABLE cycle_audit ADD CONSTRAINT cycle_audit_action_check ' || newdef;
END $$;
