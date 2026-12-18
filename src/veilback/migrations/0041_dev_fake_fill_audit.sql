-- Migration 0041 (RULES Q10, dev-only fake fill of a launched cycle). No BEGIN/COMMIT (the applier wraps the file).
--
-- 'dev_fake_fill' joins the cycle_audit actions; written only under the dev flag (surveys_dev). The action list is read from
-- the live constraint and extended, like 0038.
DO $$
DECLARE
    def text;
    newdef text;
BEGIN
    SELECT pg_get_constraintdef(oid) INTO def FROM pg_constraint
     WHERE conname = 'cycle_audit_action_check' AND conrelid = 'cycle_audit'::regclass;
    newdef := regexp_replace(def, '\]\)\)\)\s*$', ', ''dev_fake_fill''::text])))');
    IF def IS NULL OR newdef = def THEN
        RAISE EXCEPTION 'cycle_audit_action_check has an unexpected shape: %', def;
    END IF;
    ALTER TABLE cycle_audit DROP CONSTRAINT cycle_audit_action_check;
    EXECUTE 'ALTER TABLE cycle_audit ADD CONSTRAINT cycle_audit_action_check ' || newdef;
END $$;
