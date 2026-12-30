-- Migration 0315 (team report: on for new cycles, an intro text). No BEGIN/COMMIT (the applier wraps the file).
--
-- `team_report` = the manager's team report is offered for this cycle when the installation says nothing
-- (SURVEYS_TEAM_REPORTS unset). Cycles that were launched before keep it off; drafts and new cycles have it.
-- `team_intro` = one plain text per cycle shown above that report.
ALTER TABLE cycle ADD COLUMN team_report boolean NOT NULL DEFAULT false,
    ADD COLUMN team_intro text CHECK (length(team_intro) <= 2000);
ALTER TABLE cycle ALTER COLUMN team_report SET DEFAULT true;
UPDATE cycle SET team_report = true WHERE status = 'draft';
GRANT SELECT (team_report, team_intro), UPDATE (team_intro) ON cycle TO surveys_web;
-- view_as.cycle is `SELECT *`, expanded when the view was made: repeat it after adding a column (see 0061).
CREATE OR REPLACE VIEW view_as.cycle AS SELECT * FROM public.cycle;
