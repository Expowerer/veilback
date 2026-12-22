-- surveys database, migration 0049. No BEGIN/COMMIT (the applier wraps the file).
-- Per-cycle reviewer selection mode, chosen in draft and locked at launch like the other cycle settings (R4):
--   'employee' = the worker proposes colleagues, the manager approves (the existing flow);
--   'admin'    = a surveys_admin assigns the colleagues; worker proposals and manager approval are off.
-- The mode only decides who may write `participant` peer rows; the group threshold k and the 3-6 peer counts are
-- unchanged. surveys_web already holds table-level SELECT/INSERT/UPDATE on cycle (0001).

ALTER TABLE cycle ADD COLUMN reviewer_mode text NOT NULL DEFAULT 'employee'
    CHECK (reviewer_mode IN ('employee', 'admin'));

CREATE OR REPLACE FUNCTION cycle_lock_settings() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF OLD.status <> 'draft'
       AND (NEW.manager_report_view IS DISTINCT FROM OLD.manager_report_view
            OR NEW.hr_sees_comments IS DISTINCT FROM OLD.hr_sees_comments
            OR NEW.ai_paraphrase IS DISTINCT FROM OLD.ai_paraphrase
            OR NEW.free_text IS DISTINCT FROM OLD.free_text
            OR NEW.reviewer_mode IS DISTINCT FROM OLD.reviewer_mode) THEN
        RAISE EXCEPTION 'cycle settings are locked once the cycle has launched (rule R4)';
    END IF;
    RETURN NEW;
END $$;
