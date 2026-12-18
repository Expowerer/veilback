-- Migration 0023 (unlock image and aggregated; rules U1, U2, U14). No BEGIN/COMMIT (the applier wraps the file).
--
-- 1. worker_image: the worker records which deployed image it runs (DEPLOYED_IMAGE_SHA / digest, fixed charset) on the
--    window row; holders see it on the unlock page (U14). Written only by surveys_aggregate, like the window key.
-- 2. A window never opens for a cycle that was already aggregated (a report row exists or its raw answers were destroyed):
--    such a window could never run (J1) and would only collect shares for 48 h.
ALTER TABLE unlock_window ADD COLUMN worker_image text
    CHECK (worker_image IS NULL OR worker_image ~ '^[A-Za-z0-9:._@/-]{1,100}$');
GRANT UPDATE (worker_image) ON unlock_window TO surveys_aggregate;

CREATE OR REPLACE FUNCTION unlock_window_guard() RETURNS trigger LANGUAGE plpgsql
    SET search_path = pg_catalog, public, pg_temp AS $$
BEGIN
    IF TG_OP = 'INSERT' THEN
        IF NOT EXISTS (SELECT 1 FROM cycle WHERE id = NEW.cycle_id AND status = 'closed')
           OR NOT EXISTS (SELECT 1 FROM cycle_flushed WHERE cycle_id = NEW.cycle_id) THEN
            RAISE EXCEPTION 'an unlock window needs a closed cycle with the G7 close marker (rule U1)';
        END IF;
        IF EXISTS (SELECT 1 FROM report WHERE cycle_id = NEW.cycle_id)
           OR EXISTS (SELECT 1 FROM published_counts WHERE cycle_id = NEW.cycle_id AND destroyed > 0) THEN
            RAISE EXCEPTION 'this cycle is already aggregated; no unlock window (rule U1)';
        END IF;
        IF NEW.expires_at > now() + interval '48 hours 1 minute' THEN
            RAISE EXCEPTION 'an unlock window lasts at most 48 h (rule U1)';
        END IF;
    ELSE
        IF OLD.status <> 'open' AND NEW.status IS DISTINCT FROM OLD.status THEN
            RAISE EXCEPTION 'a finished unlock window cannot change (rule U1)';
        END IF;
        IF current_user = 'surveys_web' AND NEW.status NOT IN ('open', 'expired', 'cancelled') THEN
            RAISE EXCEPTION 'the web role can only expire or cancel a window (rule U2)';
        END IF;
    END IF;
    RETURN NEW;
END $$;
