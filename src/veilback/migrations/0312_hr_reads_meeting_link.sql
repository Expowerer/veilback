-- Migration 0312 (HR reads the link to the 1-2-1 summary). No BEGIN/COMMIT (the applier wraps the file).
--
-- With the new rules managers were told that HR sees only that a link is there. A cycle launched before this version keeps
-- that promise; drafts and new cycles have the link and the new text.
ALTER TABLE cycle ADD COLUMN hr_meeting_link boolean NOT NULL DEFAULT false;
ALTER TABLE cycle ALTER COLUMN hr_meeting_link SET DEFAULT true;
UPDATE cycle SET hr_meeting_link = true WHERE status = 'draft' OR NOT owner_rules;
GRANT SELECT (hr_meeting_link) ON cycle TO surveys_web;
-- view_as.cycle is `SELECT *`, expanded when the view was made: repeat it after adding a column (see 0061).
CREATE OR REPLACE VIEW view_as.cycle AS SELECT * FROM public.cycle;
