-- surveys database, migration 0100. No BEGIN/COMMIT (the applier wraps the file).
-- Which blocks the 360 report of a cycle shows, in which order. NULL = all of them in the default order (every cycle
-- made before this). The score table is always there. Like the other visibility settings it changes only while the
-- cycle is a draft. surveys_web already holds table-level SELECT/INSERT/UPDATE on cycle (0001).
ALTER TABLE cycle ADD COLUMN report_blocks text[] CONSTRAINT cycle_report_blocks_known CHECK (
    report_blocks <@ ARRAY['scores', 'radar', 'trend', 'tips', 'comments']
    AND 'scores' = ANY (report_blocks) AND cardinality(report_blocks) <= 5);

CREATE FUNCTION cycle_report_blocks_draft_only() RETURNS trigger LANGUAGE plpgsql SET search_path = pg_catalog, public, pg_temp AS $$
BEGIN
    IF NEW.report_blocks IS DISTINCT FROM OLD.report_blocks AND OLD.status <> 'draft' THEN
        RAISE EXCEPTION 'the report blocks of a cycle change only while it is a draft (rule R4)';
    END IF;
    RETURN NEW;
END $$;
REVOKE ALL ON FUNCTION cycle_report_blocks_draft_only() FROM PUBLIC;
CREATE TRIGGER cycle_report_blocks_draft_only BEFORE UPDATE OF report_blocks ON cycle
    FOR EACH ROW EXECUTE FUNCTION cycle_report_blocks_draft_only();

-- view_as.cycle is `SELECT *`, expanded when the view was made: repeat it after adding a column (see 0061).
CREATE OR REPLACE VIEW view_as.cycle AS SELECT * FROM public.cycle;
