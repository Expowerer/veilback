-- Migration 0210 (one summary of the comments per competency). No BEGIN/COMMIT (the applier wraps the file).
--
-- A cycle launched with `owner_rules` and free text shows no single comment: the aggregate job makes one summary per
-- person and competency and keeps it inside the encrypted report payload. The web role has no UPDATE on `payload`, so
-- nobody of the portal can change it. Chosen in the draft, locked at launch: whether HR reads the summaries too.
ALTER TABLE cycle ADD COLUMN summaries_for_hr boolean NOT NULL DEFAULT false;
-- view_as.cycle is `SELECT *`, expanded when the view was made: repeat it after adding a column (see 0061).
CREATE OR REPLACE VIEW view_as.cycle AS SELECT * FROM public.cycle;

CREATE FUNCTION cycle_summary_settings() RETURNS trigger LANGUAGE plpgsql
    SET search_path = pg_catalog, public, pg_temp AS $$
BEGIN
    IF OLD.status <> 'draft' AND NEW.summaries_for_hr IS DISTINCT FROM OLD.summaries_for_hr THEN
        RAISE EXCEPTION 'who reads the summaries is fixed at launch';
    END IF;
    RETURN NEW;
END $$;
REVOKE ALL ON FUNCTION cycle_summary_settings() FROM PUBLIC;
CREATE TRIGGER cycle_summary_settings BEFORE UPDATE ON cycle FOR EACH ROW EXECUTE FUNCTION cycle_summary_settings();

-- What the job needs to check a summary and to count its authors, without reading the directory or the participants.
-- The names of the directory: a summary with one of them is refused.
CREATE FUNCTION summary_person_names() RETURNS SETOF text LANGUAGE sql STABLE SECURITY DEFINER
    SET search_path = pg_catalog, public, pg_temp AS $$
    SELECT display_name FROM directory WHERE display_name IS NOT NULL
$$;
REVOKE ALL ON FUNCTION summary_person_names() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION summary_person_names() TO surveys_aggregate;

-- Per reviewee: how many people are asked both as a peer and as a direct report (they could count as two authors).
CREATE FUNCTION summary_double_roles(p_cycle uuid) RETURNS TABLE (reviewee text, people bigint)
    LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp AS $$
    SELECT d.reviewee, count(*) FROM (SELECT lower(p.reviewee) AS reviewee FROM participant p
         WHERE p.cycle_id = p_cycle AND p.role IN ('peer', 'report')
         GROUP BY lower(p.reviewee), lower(p.reviewer) HAVING count(*) > 1) d
     GROUP BY d.reviewee
$$;
REVOKE ALL ON FUNCTION summary_double_roles(uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION summary_double_roles(uuid) TO surveys_aggregate;
