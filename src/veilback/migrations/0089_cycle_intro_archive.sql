-- Migration 0089 (cycle intro text and the archive of finished cycles). No BEGIN/COMMIT (the applier wraps the file).
--
-- 1. `cycle.intro`: the text a respondent reads before the first question. It is part of the form, so it changes only
--    while the cycle is a draft, as the questions do.
ALTER TABLE cycle ADD COLUMN intro text NOT NULL DEFAULT '' CHECK (length(intro) <= 4000);

CREATE FUNCTION cycle_intro_draft_only() RETURNS trigger LANGUAGE plpgsql SET search_path = pg_catalog, public, pg_temp AS $$
BEGIN
    IF NEW.intro IS DISTINCT FROM OLD.intro AND OLD.status <> 'draft' THEN
        RAISE EXCEPTION 'the intro of a cycle changes only while it is a draft (rule C1)';
    END IF;
    RETURN NEW;
END $$;
REVOKE ALL ON FUNCTION cycle_intro_draft_only() FROM PUBLIC;
CREATE TRIGGER cycle_intro_draft_only BEFORE UPDATE OF intro ON cycle
    FOR EACH ROW EXECUTE FUNCTION cycle_intro_draft_only();

-- view_as.cycle is `SELECT *`, expanded when the view was made: repeat it after adding a column (see 0061).
CREATE OR REPLACE VIEW view_as.cycle AS SELECT * FROM public.cycle;
