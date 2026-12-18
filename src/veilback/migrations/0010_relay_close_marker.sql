-- Migration 0010 (RULES G7 close marker, G8 restarts). No BEGIN/COMMIT (the applier wraps the file).
--
-- G7: the relay's final write for a closed cycle sets a per-cycle "flushed" marker in the same transaction. From
--     then on the database (trigger, whoever inserts) refuses any submission or spent-token insert for that cycle.
--     J1 (aggregate) and U1 (unlock window) read the marker: `SELECT 1 FROM cycle_flushed WHERE cycle_id = $1`.
-- G8: the relay records a clean shutdown. A start without one is an unclean start: one event row per launched
--     cycle, carrying the window the participant notice names. No mail is sent here; the web side reads the rows.

-- ---- G7 ---------------------------------------------------------------------------------------------------------
CREATE TABLE cycle_flushed (
    cycle_id uuid PRIMARY KEY REFERENCES cycle (id) ON DELETE CASCADE
);
GRANT SELECT ON cycle_flushed TO surveys_web, surveys_aggregate;

-- The relay may write the marker only through this function, and only for a cycle that is closed (or released).
-- It is called by the relay in the transaction of the cycle's last batch. Idempotent.
CREATE FUNCTION relay_mark_flushed(p_cycle uuid) RETURNS void
    LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp AS $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM cycle WHERE id = p_cycle AND status IN ('closed', 'released')) THEN
        RAISE EXCEPTION 'a cycle is marked flushed only once it is closed (rule G7)' USING ERRCODE = 'SV003';
    END IF;
    INSERT INTO cycle_flushed (cycle_id) VALUES (p_cycle) ON CONFLICT DO NOTHING;
END $$;
REVOKE ALL ON FUNCTION relay_mark_flushed(uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION relay_mark_flushed(uuid) TO surveys_submit;

-- Closed cycles whose marker is still missing: the relay's tick sets it even when it holds no answers for them.
CREATE FUNCTION relay_unflushed_closed() RETURNS SETOF uuid
    LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp AS $$
    SELECT c.id FROM cycle c
    WHERE c.status IN ('closed', 'released') AND NOT EXISTS (SELECT 1 FROM cycle_flushed f WHERE f.cycle_id = c.id)
$$;
REVOKE ALL ON FUNCTION relay_unflushed_closed() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION relay_unflushed_closed() TO surveys_submit;

-- After the marker no ballot may be added. SQLSTATE 'SV002' lets the relay tell this refusal from any other error
-- (a late answer that was waiting in memory is dropped; the cycle is closed). Definer: surveys_submit cannot SELECT
-- cycle_flushed.
CREATE FUNCTION refuse_flushed_cycle() RETURNS trigger
    LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp AS $$
BEGIN
    IF EXISTS (SELECT 1 FROM cycle_flushed WHERE cycle_id = NEW.cycle_id) THEN
        RAISE EXCEPTION 'cycle already flushed, no more answers (rule G7)' USING ERRCODE = 'SV002';
    END IF;
    RETURN NEW;
END $$;
REVOKE ALL ON FUNCTION refuse_flushed_cycle() FROM PUBLIC;
CREATE TRIGGER submission_refuse_flushed BEFORE INSERT ON submission
    FOR EACH ROW EXECUTE FUNCTION refuse_flushed_cycle();
CREATE TRIGGER spent_token_refuse_flushed BEFORE INSERT ON spent_token
    FOR EACH ROW EXECUTE FUNCTION refuse_flushed_cycle();

-- ---- G8 ---------------------------------------------------------------------------------------------------------
-- One row: the current run. `clean_shutdown` is false from start until the relay has flushed and stopped. No
-- per-answer or per-tick write ever touches it (no timing of arrivals is stored).
CREATE TABLE relay_run (
    only_row       boolean PRIMARY KEY DEFAULT true CHECK (only_row),
    started_at     timestamptz NOT NULL,
    clean_shutdown boolean NOT NULL
);

-- Outbox of unclean starts, one row per launched cycle. The window is "from the previous start to this start":
-- the answers the previous run may have held in memory were accepted inside it. notified_at is set by whoever
-- sends the notices (not built here).
CREATE TABLE relay_unclean_start (
    id          uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    cycle_id    uuid NOT NULL REFERENCES cycle (id) ON DELETE CASCADE,
    window_from timestamptz NOT NULL,
    window_to   timestamptz NOT NULL,
    notified_at timestamptz
);
GRANT SELECT, UPDATE (notified_at) ON relay_unclean_start TO surveys_web;

-- Called once when the relay starts. Returns how many events it recorded (0 = clean start or first start).
CREATE FUNCTION relay_start() RETURNS integer
    LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp AS $$
DECLARE
    prev relay_run%ROWTYPE;
    n integer := 0;
BEGIN
    SELECT * INTO prev FROM relay_run FOR UPDATE;
    IF FOUND AND NOT prev.clean_shutdown THEN
        INSERT INTO relay_unclean_start (cycle_id, window_from, window_to)
        SELECT id, prev.started_at, now() FROM cycle WHERE status = 'launched';
        GET DIAGNOSTICS n = ROW_COUNT;
    END IF;
    INSERT INTO relay_run (started_at, clean_shutdown) VALUES (now(), false)
    ON CONFLICT (only_row) DO UPDATE SET started_at = excluded.started_at, clean_shutdown = false;
    RETURN n;
END $$;

-- Called by the relay at the end of a normal shutdown, only when it holds no waiting answers.
CREATE FUNCTION relay_clean_shutdown() RETURNS void
    LANGUAGE sql SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp AS $$
    UPDATE relay_run SET clean_shutdown = true
$$;
REVOKE ALL ON FUNCTION relay_start() FROM PUBLIC;
REVOKE ALL ON FUNCTION relay_clean_shutdown() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION relay_start(), relay_clean_shutdown() TO surveys_submit;
