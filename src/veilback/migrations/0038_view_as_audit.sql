-- Migration 0038 (RULES W7: «Переглянути як…» on dev). No BEGIN/COMMIT (the applier wraps the file).
--
-- Start and stop of a view-as session are audited in the existing cycle_audit journal (actor = the real person, detail =
-- whom, no answer content anywhere). Such a row belongs to no cycle, so cycle_id becomes nullable, but only for these two
-- actions. The action list is read from the live constraint and extended, like 0036.
DO $$
DECLARE
    def text;
    newdef text;
BEGIN
    SELECT pg_get_constraintdef(oid) INTO def FROM pg_constraint
     WHERE conname = 'cycle_audit_action_check' AND conrelid = 'cycle_audit'::regclass;
    newdef := regexp_replace(def, '\]\)\)\)\s*$', ', ''view_as_start''::text, ''view_as_stop''::text])))');
    IF def IS NULL OR newdef = def THEN
        RAISE EXCEPTION 'cycle_audit_action_check has an unexpected shape: %', def;
    END IF;
    ALTER TABLE cycle_audit DROP CONSTRAINT cycle_audit_action_check;
    EXECUTE 'ALTER TABLE cycle_audit ADD CONSTRAINT cycle_audit_action_check ' || newdef;
END $$;

ALTER TABLE cycle_audit ALTER COLUMN cycle_id DROP NOT NULL;
ALTER TABLE cycle_audit ADD CONSTRAINT cycle_audit_cycle_or_view_as
    CHECK (cycle_id IS NOT NULL OR action IN ('view_as_start', 'view_as_stop'));

-- While a person views as someone else, the web connection runs with search_path = view_as, public, so every unqualified
-- `cycle` in the app's SQL means the view below: TEST cycles only. A view in its own schema, not a temp view: surveys_web
-- has no TEMP privilege (and should not get one). Read-only like the rest of the feature; nothing writes through it.
CREATE SCHEMA view_as;
CREATE VIEW view_as.cycle AS SELECT * FROM public.cycle WHERE name LIKE 'TEST%';
GRANT USAGE ON SCHEMA view_as TO surveys_web;
GRANT SELECT ON view_as.cycle TO surveys_web;
