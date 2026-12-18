-- Migration 0022 (release needs aggregation). No BEGIN/COMMIT (the applier wraps it).
-- "Aggregated" is not a cycle status, so the database reads it from what the aggregation leaves behind: report rows and
-- published_counts.destroyed > 0 (both written in the J5 transaction).
--
-- V4/C3: a cycle moves closed -> released only after aggregation. Releasing a closed cycle that has no reports would
-- make J1/U1/C4 refuse it forever (status `released` is final), and its answers could never be reported.
CREATE FUNCTION cycle_release_needs_aggregation() RETURNS trigger LANGUAGE plpgsql
    SET search_path = pg_catalog, public, pg_temp AS $$
BEGIN
    IF NEW.status = 'released' AND OLD.status IS DISTINCT FROM 'released' THEN
        IF NOT EXISTS (SELECT 1 FROM report WHERE cycle_id = NEW.id)
           OR NOT EXISTS (SELECT 1 FROM published_counts WHERE cycle_id = NEW.id AND destroyed > 0) THEN
            RAISE EXCEPTION 'a cycle is released only after its answers were aggregated and destroyed (rule V4)';
        END IF;
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER cycle_release_needs_aggregation BEFORE UPDATE OF status ON cycle
    FOR EACH ROW EXECUTE FUNCTION cycle_release_needs_aggregation();

-- C4: an aggregated cycle (it has reports) is not abandoned: it is reported, not dead. Same signature and grants as 0011.
CREATE OR REPLACE FUNCTION abandon_cycle_finish(p_cycle uuid, p_actor text, p_holder text) RETURNS void
    LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp AS $$
BEGIN
    IF EXISTS (SELECT 1 FROM report WHERE cycle_id = p_cycle) THEN
        RAISE EXCEPTION 'an aggregated cycle has reports and is not abandoned (rule C4)';
    END IF;
    UPDATE cycle SET status = 'abandoned' WHERE id = p_cycle AND status = 'closed';
    IF NOT FOUND THEN
        RAISE EXCEPTION 'only a closed cycle can be abandoned (rule C4)';
    END IF;
    INSERT INTO cycle_audit (cycle_id, action, actor, holder) VALUES (p_cycle, 'abandon', p_actor, p_holder);
END $$;
