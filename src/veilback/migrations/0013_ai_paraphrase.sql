-- surveys database, migration 0013 (RULES P1-P3; scorecard unit `ai-summary`). No BEGIN/COMMIT (the applier wraps the file).
-- Per-cycle switch: paraphrase the comments of this cycle with the Anthropic API inside the aggregate job.
-- Off by default; locked at launch like the other cycle settings (R4); the aggregate job may read it, nothing else.
-- surveys_web already holds table-level SELECT/INSERT/UPDATE on cycle (0001), so it covers the new column.

ALTER TABLE cycle ADD COLUMN ai_paraphrase boolean NOT NULL DEFAULT false;

GRANT SELECT (ai_paraphrase) ON cycle TO surveys_aggregate;

CREATE OR REPLACE FUNCTION cycle_lock_settings() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF OLD.status <> 'draft'
       AND (NEW.manager_report_view IS DISTINCT FROM OLD.manager_report_view
            OR NEW.hr_sees_comments IS DISTINCT FROM OLD.hr_sees_comments
            OR NEW.ai_paraphrase IS DISTINCT FROM OLD.ai_paraphrase) THEN
        RAISE EXCEPTION 'cycle settings are locked once the cycle has launched (rule R4)';
    END IF;
    RETURN NEW;
END $$;
