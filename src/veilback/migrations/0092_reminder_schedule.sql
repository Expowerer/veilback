-- Migration 0092 (per-cycle reminder schedule; the report mail goes to the person, not to an address text).
-- No BEGIN/COMMIT (the applier wraps the file).
--
-- 1. `cycle.reminder_days`: on which days before the deadline the automatic reminders go (0 = the deadline day itself).
--    The default is what every cycle did until now. Set in the draft settings.
ALTER TABLE cycle ADD COLUMN reminder_days smallint[] NOT NULL DEFAULT '{2,1}'
    CHECK (cardinality(reminder_days) BETWEEN 1 AND 6 AND array_position(reminder_days, NULL) IS NULL
           AND 0 <= ALL (reminder_days) AND 30 >= ALL (reminder_days));
GRANT SELECT (reminder_days) ON cycle TO surveys_notify;

-- 2. «Your report is available» finds the reviewee by the person recorded at release and skips people who left.
GRANT SELECT (reviewee_person, reviewee_left) ON report TO surveys_notify;

-- view_as.cycle is `SELECT *`, expanded when the view was made: repeat it after adding a column (see 0061).
CREATE OR REPLACE VIEW view_as.cycle AS SELECT * FROM public.cycle;
