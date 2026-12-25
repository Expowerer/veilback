-- Migration 0186 (when a cycle was closed). No BEGIN/COMMIT (the applier wraps the file).
--
-- A report nobody could check (0120) is never opened, so its retention period had nothing to count from and it stayed for
-- ever. It now counts from the closing of its cycle. Only the job that removes old data reads the time.
CREATE TABLE cycle_closed_time (
    cycle_id  uuid PRIMARY KEY REFERENCES cycle (id) ON DELETE CASCADE,
    closed_at timestamptz NOT NULL DEFAULT now()
);
GRANT SELECT ON cycle_closed_time TO surveys_retention;
-- Closed before this migration: the opening of the results is the nearest later time known, else now.
INSERT INTO cycle_closed_time (cycle_id, closed_at)
SELECT c.id, coalesce(a.aggregated_at, now()) FROM cycle c LEFT JOIN cycle_aggregation_time a ON a.cycle_id = c.id
 WHERE c.status IN ('closed', 'released');

CREATE FUNCTION cycle_closed_time_stamp() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER
    SET search_path = pg_catalog, public, pg_temp AS $$
BEGIN
    INSERT INTO cycle_closed_time (cycle_id) VALUES (NEW.id) ON CONFLICT DO NOTHING;
    RETURN NULL;
END $$;
REVOKE ALL ON FUNCTION cycle_closed_time_stamp() FROM PUBLIC;
CREATE TRIGGER cycle_closed_time_stamp AFTER UPDATE OF status ON cycle
    FOR EACH ROW WHEN (NEW.status = 'closed' AND OLD.status IS DISTINCT FROM 'closed') EXECUTE FUNCTION cycle_closed_time_stamp();
