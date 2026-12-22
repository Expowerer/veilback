-- Migration 0076 (changing one's mind about a cycle). No BEGIN/COMMIT (the applier wraps the file).
--
-- 1. cycle_change: who deleted, renamed, moved a deadline, cancelled or auto-closed. No foreign key: it outlives the cycle.
-- 2. Delete a draft cycle / draft wave / a series with no launched wave.
-- 3. Rename before release; move the deadline of a launched cycle.
-- 4. Cancel: the web role only RECORDS the request (and closes a launched cycle). The answers are destroyed by the job that
--    runs as surveys_aggregate, through the existing abandon path. surveys_web gets no right on any answer table.
-- 5. A cycle with a deadline closes itself (same two writes as the hand close).
-- Every function returns a short code; 'ok' is the only success. A real cycle is refused by every one of them.

CREATE TABLE cycle_change (
    id       bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    cycle_id uuid NOT NULL,   -- or the series id for 'delete_series'
    action   text NOT NULL,
    actor    text NOT NULL,
    detail   text NOT NULL DEFAULT '',
    at       timestamptz NOT NULL DEFAULT now()
);
GRANT SELECT ON cycle_change TO surveys_web;

CREATE TABLE cycle_cancel_request (
    cycle_id     uuid PRIMARY KEY REFERENCES cycle (id),  -- one request per cycle
    requested_by text NOT NULL,
    reason       text NOT NULL CHECK (length(btrim(reason)) BETWEEN 1 AND 500),
    at           timestamptz NOT NULL DEFAULT now()
);
GRANT SELECT ON cycle_cancel_request TO surveys_web;

ALTER TABLE published_counts DROP CONSTRAINT published_counts_abandon_reason_check;
ALTER TABLE published_counts ADD CONSTRAINT published_counts_abandon_reason_check
    CHECK (abandon_reason IN ('holder_leak', 'holders_left', 'cancelled'));

-- ---- delete
CREATE FUNCTION delete_draft_cycle(p_cycle uuid, p_actor text, p_name text) RETURNS text
    LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp AS $$
DECLARE
    c cycle%ROWTYPE;
BEGIN
    SELECT * INTO c FROM cycle WHERE id = p_cycle FOR UPDATE;
    IF NOT FOUND THEN RETURN 'not_found'; END IF;
    IF c.real_run THEN RETURN 'real'; END IF;
    IF c.status <> 'draft' THEN RETURN 'status'; END IF;
    IF p_name IS DISTINCT FROM c.name THEN RETURN 'name'; END IF;
    INSERT INTO cycle_change (cycle_id, action, actor, detail, at)  -- the draft's own audit rows are kept here
        SELECT a.cycle_id, 'draft_history', a.actor, left(a.action || ': ' || coalesce(a.detail, ''), 500), a.at
          FROM cycle_audit a WHERE a.cycle_id = p_cycle;
    INSERT INTO cycle_change (cycle_id, action, actor, detail) VALUES (p_cycle, 'delete_draft', p_actor, c.kind || ': ' || c.name);
    DELETE FROM cycle_audit WHERE cycle_id = p_cycle;
    DELETE FROM pulse_wave_question WHERE cycle_id = p_cycle;
    DELETE FROM pulse_segment_frame WHERE cycle_id = p_cycle;
    DELETE FROM pulse_audience WHERE cycle_id = p_cycle;
    DELETE FROM pulse_wave WHERE cycle_id = p_cycle;
    DELETE FROM report_access_override WHERE cycle_id = p_cycle;
    DELETE FROM notify_outbox WHERE cycle_id = p_cycle;  -- invitations of outside reviewers waiting for the launch
    DELETE FROM external_reviewer WHERE cycle_id = p_cycle;
    DELETE FROM participant WHERE cycle_id = p_cycle;
    DELETE FROM cycle_question WHERE cycle_id = p_cycle;
    DELETE FROM cycle WHERE id = p_cycle;
    RETURN 'ok';
END $$;

CREATE FUNCTION delete_pulse_series(p_series uuid, p_actor text, p_name text) RETURNS text
    LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp AS $$
DECLARE
    s pulse_series%ROWTYPE;
    w record;
    code text;
BEGIN
    SELECT * INTO s FROM pulse_series WHERE id = p_series FOR UPDATE;  -- draft_wave takes the same lock
    IF NOT FOUND THEN RETURN 'not_found'; END IF;
    PERFORM 1 FROM cycle c JOIN pulse_wave pw ON pw.cycle_id = c.id WHERE pw.series_id = p_series FOR UPDATE OF c;
    IF EXISTS (SELECT 1 FROM cycle c JOIN pulse_wave pw ON pw.cycle_id = c.id
                WHERE pw.series_id = p_series AND (c.status <> 'draft' OR c.real_run)) THEN
        RETURN 'status';
    END IF;
    IF p_name IS DISTINCT FROM s.name THEN RETURN 'name'; END IF;
    FOR w IN SELECT c.id, c.name FROM cycle c JOIN pulse_wave pw ON pw.cycle_id = c.id WHERE pw.series_id = p_series LOOP
        code := delete_draft_cycle(w.id, p_actor, w.name);
        IF code <> 'ok' THEN RAISE EXCEPTION 'a draft wave of the series could not be deleted (%)', code; END IF;
    END LOOP;
    DELETE FROM pulse_series WHERE id = p_series;
    INSERT INTO cycle_change (cycle_id, action, actor, detail) VALUES (p_series, 'delete_series', p_actor, s.name);
    RETURN 'ok';
END $$;

-- ---- rename and deadline
CREATE FUNCTION cycle_name_frozen() RETURNS trigger LANGUAGE plpgsql SET search_path = pg_catalog, public, pg_temp AS $$
BEGIN
    IF NEW.name IS DISTINCT FROM OLD.name AND OLD.status IN ('released', 'abandoned') THEN
        RAISE EXCEPTION 'a released or abandoned cycle keeps its name';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER cycle_name_frozen BEFORE UPDATE OF name ON cycle FOR EACH ROW EXECUTE FUNCTION cycle_name_frozen();

CREATE FUNCTION rename_cycle(p_cycle uuid, p_actor text, p_name text) RETURNS text
    LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp AS $$
DECLARE
    c cycle%ROWTYPE;
BEGIN
    SELECT * INTO c FROM cycle WHERE id = p_cycle FOR UPDATE;
    IF NOT FOUND THEN RETURN 'not_found'; END IF;
    IF c.real_run THEN RETURN 'real'; END IF;
    IF c.status NOT IN ('draft', 'launched', 'closed') THEN RETURN 'status'; END IF;
    IF p_name IS NULL OR p_name <> btrim(p_name) OR length(p_name) NOT BETWEEN 1 AND 200 THEN RETURN 'bad_name'; END IF;
    IF p_name = c.name THEN RETURN 'ok'; END IF;
    UPDATE cycle SET name = p_name WHERE id = p_cycle;
    INSERT INTO cycle_change (cycle_id, action, actor, detail) VALUES (p_cycle, 'rename', p_actor, c.name || ' -> ' || p_name);
    RETURN 'ok';
END $$;

-- A launched wave's row stays frozen except for its closing date, which follows the moved deadline.
DROP TRIGGER pulse_wave_frozen ON pulse_wave;
CREATE TRIGGER pulse_wave_frozen BEFORE INSERT OR DELETE ON pulse_wave
    FOR EACH ROW EXECUTE FUNCTION pulse_wave_frozen();
CREATE TRIGGER pulse_wave_frozen_update BEFORE UPDATE ON pulse_wave FOR EACH ROW
    WHEN ((to_jsonb(NEW) - 'closes_on') IS DISTINCT FROM (to_jsonb(OLD) - 'closes_on'))
    EXECUTE FUNCTION pulse_wave_frozen();
CREATE FUNCTION pulse_wave_date_movable() RETURNS trigger LANGUAGE plpgsql SET search_path = pg_catalog, public, pg_temp AS $$
BEGIN
    IF (SELECT status FROM cycle WHERE id = NEW.cycle_id) NOT IN ('draft', 'launched') THEN
        RAISE EXCEPTION 'the closing date of a wave moves only while it is a draft or launched';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER pulse_wave_date BEFORE UPDATE OF closes_on ON pulse_wave FOR EACH ROW
    WHEN (NEW.closes_on IS DISTINCT FROM OLD.closes_on) EXECUTE FUNCTION pulse_wave_date_movable();

CREATE FUNCTION move_deadline(p_cycle uuid, p_actor text, p_closes timestamptz) RETURNS text
    LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp AS $$
DECLARE
    c cycle%ROWTYPE;
BEGIN
    SELECT * INTO c FROM cycle WHERE id = p_cycle FOR UPDATE;
    IF NOT FOUND THEN RETURN 'not_found'; END IF;
    IF c.real_run THEN RETURN 'real'; END IF;
    IF c.status <> 'launched' THEN RETURN 'status'; END IF;
    IF p_closes IS NULL OR p_closes <= now() THEN RETURN 'past'; END IF;
    UPDATE cycle SET closes_at = p_closes WHERE id = p_cycle;
    UPDATE pulse_wave SET closes_on = (p_closes AT TIME ZONE 'Europe/Kyiv')::date WHERE cycle_id = p_cycle;
    INSERT INTO cycle_change (cycle_id, action, actor, detail) VALUES (p_cycle, 'deadline', p_actor,
        coalesce(to_char(c.closes_at AT TIME ZONE 'Europe/Kyiv', 'YYYY-MM-DD HH24:MI'), '-') || ' -> '
        || to_char(p_closes AT TIME ZONE 'Europe/Kyiv', 'YYYY-MM-DD HH24:MI'));
    RETURN 'ok';
END $$;

-- ---- cancel
-- Call under the transition lock (the aggregation takes it too, so "not opened yet" cannot change underneath).
CREATE FUNCTION request_cycle_cancel(p_cycle uuid, p_actor text, p_name text, p_reason text) RETURNS text
    LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp AS $$
DECLARE
    c cycle%ROWTYPE;
BEGIN
    SELECT * INTO c FROM cycle WHERE id = p_cycle FOR UPDATE;
    IF NOT FOUND THEN RETURN 'not_found'; END IF;
    IF c.real_run THEN RETURN 'real'; END IF;
    IF EXISTS (SELECT 1 FROM cycle_cancel_request WHERE cycle_id = p_cycle) THEN RETURN 'already'; END IF;
    IF c.status NOT IN ('launched', 'closed') THEN RETURN 'status'; END IF;
    IF EXISTS (SELECT 1 FROM report WHERE cycle_id = p_cycle) OR EXISTS (SELECT 1 FROM pulse_result WHERE cycle_id = p_cycle)
       OR EXISTS (SELECT 1 FROM published_counts WHERE cycle_id = p_cycle AND destroyed > 0) THEN
        RETURN 'opened';
    END IF;
    IF EXISTS (SELECT 1 FROM unlock_window WHERE cycle_id = p_cycle AND status = 'open' AND expires_at > now()) THEN
        RETURN 'opening';
    END IF;
    IF p_name IS DISTINCT FROM c.name THEN RETURN 'name'; END IF;
    IF p_reason IS NULL OR length(btrim(p_reason)) NOT BETWEEN 1 AND 500 THEN RETURN 'reason'; END IF;
    IF c.status = 'launched' THEN  -- C5: closed, signing private keys deleted in the same step
        UPDATE cycle SET status = 'closed' WHERE id = p_cycle;
        UPDATE cycle_role_key SET sign_private_key_enc = NULL WHERE cycle_id = p_cycle;
    END IF;
    INSERT INTO cycle_cancel_request (cycle_id, requested_by, reason) VALUES (p_cycle, p_actor, btrim(p_reason));
    INSERT INTO cycle_change (cycle_id, action, actor, detail) VALUES (p_cycle, 'cancel_request', p_actor, btrim(p_reason));
    RETURN 'ok';
END $$;

-- A cycle asked to be cancelled is never opened: no unlock window, no report, no pulse result.
CREATE FUNCTION refuse_cancelled_cycle() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER
    SET search_path = pg_catalog, public, pg_temp AS $$
BEGIN
    IF EXISTS (SELECT 1 FROM cycle_cancel_request r WHERE r.cycle_id = NEW.cycle_id) THEN
        RAISE EXCEPTION 'the cycle is being cancelled: its answers are not opened';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER unlock_window_not_cancelled BEFORE INSERT ON unlock_window
    FOR EACH ROW EXECUTE FUNCTION refuse_cancelled_cycle();
CREATE TRIGGER report_not_cancelled BEFORE INSERT ON report FOR EACH ROW EXECUTE FUNCTION refuse_cancelled_cycle();
CREATE TRIGGER pulse_result_not_cancelled BEFORE INSERT ON pulse_result
    FOR EACH ROW EXECUTE FUNCTION refuse_cancelled_cycle();

-- For the job: closed, asked to be cancelled, and the relay has written its last ballot (G7).
CREATE FUNCTION pending_cycle_cancellations() RETURNS TABLE (cycle_id uuid, actor text)
    LANGUAGE sql SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp AS $$
    SELECT r.cycle_id, r.requested_by FROM cycle_cancel_request r JOIN cycle c ON c.id = r.cycle_id
     WHERE c.status = 'closed' AND NOT c.real_run AND EXISTS (SELECT 1 FROM cycle_flushed f WHERE f.cycle_id = r.cycle_id)
$$;

-- ---- deadline
-- A deadline that had already passed at launch closes nothing by itself: closing destroys the signing keys for good.
CREATE FUNCTION due_cycles() RETURNS SETOF uuid
    LANGUAGE sql SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp AS $$
    SELECT id FROM cycle WHERE status = 'launched' AND NOT real_run AND closes_at IS NOT NULL
       AND closes_at > launched_at AND closes_at <= now() - interval '1 minute'
$$;

CREATE FUNCTION close_due_cycle(p_cycle uuid) RETURNS boolean
    LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp AS $$
BEGIN
    UPDATE cycle SET status = 'closed' WHERE id = p_cycle AND status = 'launched' AND NOT real_run
       AND closes_at IS NOT NULL AND closes_at > launched_at AND closes_at <= now() - interval '1 minute';
    IF NOT FOUND THEN RETURN false; END IF;
    UPDATE cycle_role_key SET sign_private_key_enc = NULL WHERE cycle_id = p_cycle;
    INSERT INTO cycle_change (cycle_id, action, actor) VALUES (p_cycle, 'auto_close', 'system:deadline');
    RETURN true;
END $$;

REVOKE ALL ON FUNCTION delete_draft_cycle(uuid, text, text), delete_pulse_series(uuid, text, text),
    rename_cycle(uuid, text, text), move_deadline(uuid, text, timestamptz), request_cycle_cancel(uuid, text, text, text),
    pending_cycle_cancellations(), due_cycles(), close_due_cycle(uuid), refuse_cancelled_cycle(), cycle_name_frozen(),
    pulse_wave_date_movable() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION delete_draft_cycle(uuid, text, text), delete_pulse_series(uuid, text, text),
    rename_cycle(uuid, text, text), move_deadline(uuid, text, timestamptz), request_cycle_cancel(uuid, text, text, text)
    TO surveys_web;
GRANT EXECUTE ON FUNCTION pending_cycle_cancellations(), due_cycles(), close_due_cycle(uuid) TO surveys_aggregate;
