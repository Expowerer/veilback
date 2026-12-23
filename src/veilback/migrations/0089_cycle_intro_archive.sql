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

-- 2. Archive: a published or cancelled cycle leaves the main list of cycles and can be brought back. Only the list changes: nothing of
--    the cycle is moved or deleted, reports stay readable.
ALTER TABLE cycle ADD COLUMN archived_at timestamptz
    CHECK (archived_at IS NULL OR status IN ('released', 'abandoned'));

CREATE FUNCTION set_cycle_archived(p_cycle uuid, p_actor text, p_on boolean) RETURNS boolean
    LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp AS $$
BEGIN
    UPDATE cycle SET archived_at = CASE WHEN p_on THEN now() END
     WHERE id = p_cycle AND kind = '360' AND status IN ('released', 'abandoned')
       AND (archived_at IS NULL) = p_on;
    IF NOT FOUND THEN RETURN false; END IF;
    INSERT INTO cycle_change (cycle_id, action, actor) VALUES (p_cycle, CASE WHEN p_on THEN 'archive' ELSE 'restore' END, p_actor);
    RETURN true;
END $$;
REVOKE ALL ON FUNCTION set_cycle_archived(uuid, text, boolean) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION set_cycle_archived(uuid, text, boolean) TO surveys_web;

-- 3. The add-people page shows how many answers a group will need (0087): the web role reads the same counts the
--    aggregate job adds to k. Counts per reviewee x role only, no reviewer.
GRANT EXECUTE ON FUNCTION reissue_counts(uuid), outside_reviewer_counts(uuid), late_reviewer_counts(uuid) TO surveys_web;

-- view_as.cycle is `SELECT *`, expanded when the view was made: repeat it after adding a column (see 0061).
CREATE OR REPLACE VIEW view_as.cycle AS SELECT * FROM public.cycle;
