-- Migration 0141 (no "cannot rate" in the self review). No BEGIN/COMMIT (the applier wraps the file).
--
-- Fixed at launch: cycles that are already running keep the option, a 360 cycle launched from now on does not have it.
ALTER TABLE cycle ADD COLUMN self_cannot_rate boolean NOT NULL DEFAULT true;

CREATE FUNCTION cycle_self_cannot_rate() RETURNS trigger LANGUAGE plpgsql
    SET search_path = pg_catalog, public, pg_temp AS $$
BEGIN
    IF OLD.status <> 'draft' THEN
        NEW.self_cannot_rate := OLD.self_cannot_rate;
    ELSIF NEW.status = 'launched' AND NEW.kind = '360' THEN
        NEW.self_cannot_rate := false;
    END IF;
    RETURN NEW;
END $$;
REVOKE ALL ON FUNCTION cycle_self_cannot_rate() FROM PUBLIC;
CREATE TRIGGER cycle_self_cannot_rate BEFORE UPDATE OF status, self_cannot_rate ON cycle
    FOR EACH ROW EXECUTE FUNCTION cycle_self_cannot_rate();

CREATE OR REPLACE VIEW view_as.cycle AS SELECT * FROM public.cycle;
