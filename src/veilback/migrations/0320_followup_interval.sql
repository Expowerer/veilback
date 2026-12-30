-- Migration 0320 (the reminder to the direct manager, 0296: how often is a setting of the cycle). No BEGIN/COMMIT (the
-- applier wraps the file).
--
-- 3 = every 3 working days (new cycles and drafts), 7 = once a week. A cycle already launched keeps the week it was
-- launched with. The setting is fixed at the launch, like the two of 0295.
ALTER TABLE cycle ADD COLUMN low_reminder_days smallint NOT NULL DEFAULT 7 CHECK (low_reminder_days IN (3, 7));
ALTER TABLE cycle ALTER COLUMN low_reminder_days SET DEFAULT 3;
UPDATE cycle SET low_reminder_days = 3 WHERE status = 'draft';
CREATE OR REPLACE VIEW view_as.cycle AS SELECT * FROM public.cycle;  -- see 0061
GRANT SELECT (low_reminder_days), UPDATE (low_reminder_days) ON cycle TO surveys_web;
GRANT SELECT (low_reminder_days) ON cycle TO surveys_notify;
DROP TRIGGER cycle_followup_fixed ON cycle;
CREATE TRIGGER cycle_followup_fixed BEFORE UPDATE OF tips_in_report, low_reminder, low_reminder_days ON cycle FOR EACH ROW
    WHEN (OLD.status <> 'draft' AND (NEW.tips_in_report, NEW.low_reminder, NEW.low_reminder_days)
          IS DISTINCT FROM (OLD.tips_in_report, OLD.low_reminder, OLD.low_reminder_days))
    EXECUTE FUNCTION cycle_followup_fixed();
