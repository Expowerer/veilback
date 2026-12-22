-- surveys database, migration 0050. No BEGIN/COMMIT (the applier wraps the file).
-- Per-cycle access level of the finished report, set in draft and locked at launch (R4). Stored and shown here;
-- the report view enforces it (it only narrows what manager_report_view / hr_sees_comments already allow):
--   'view'  = read in the portal only; 'share' = read and share (the default); 'full' = read, share and export.
-- surveys_web already holds table-level SELECT/INSERT/UPDATE on cycle (0001).

ALTER TABLE cycle ADD COLUMN report_access_level text NOT NULL DEFAULT 'share'
    CHECK (report_access_level IN ('view', 'share', 'full'));

CREATE OR REPLACE FUNCTION cycle_lock_settings() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF OLD.status <> 'draft'
       AND (NEW.manager_report_view IS DISTINCT FROM OLD.manager_report_view
            OR NEW.hr_sees_comments IS DISTINCT FROM OLD.hr_sees_comments
            OR NEW.ai_paraphrase IS DISTINCT FROM OLD.ai_paraphrase
            OR NEW.free_text IS DISTINCT FROM OLD.free_text
            OR NEW.reviewer_mode IS DISTINCT FROM OLD.reviewer_mode
            OR NEW.report_access_level IS DISTINCT FROM OLD.report_access_level) THEN
        RAISE EXCEPTION 'cycle settings are locked once the cycle has launched (rule R4)';
    END IF;
    RETURN NEW;
END $$;
