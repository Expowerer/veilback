-- Migration 0061 (RULES W7.4). No BEGIN/COMMIT (the applier wraps the file).
--
-- `SELECT *` in a view is expanded when the view is created, so view_as.cycle (0040) lacked every column added to
-- public.cycle since then and the view-as pages failed with "column does not exist". This re-expands it over the columns
-- that exist now. New columns are only ever appended, so CREATE OR REPLACE is enough; it keeps the owner and the grants
-- (SELECT for surveys_web only), and the view still has no options, as in 0040.
-- A later migration that adds a column to public.cycle must repeat this statement; tests/test_surveys_guards.py checks it.
CREATE OR REPLACE VIEW view_as.cycle AS SELECT * FROM public.cycle;
