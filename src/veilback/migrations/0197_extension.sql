-- Migration 0197 (one deadline, extended for everybody). No BEGIN/COMMIT (the applier wraps the file).
--
-- In a cycle with `owner_rules` an administrator or HR moves the deadline later, until the cycle is closed; the date it
-- had is kept in `extended_from`. Nothing closes such a cycle by itself, so an extension is possible after the deadline.

CREATE FUNCTION may_move_deadline(p_actor text) RETURNS boolean LANGUAGE sql STABLE SECURITY DEFINER
    SET search_path = pg_catalog, public, pg_temp AS $$
    SELECT EXISTS (SELECT 1 FROM directory_grant g JOIN directory d ON d.person_key = g.person_key
                    WHERE lower(d.work_email) = lower(p_actor) AND g.scope IN ('surveys_admin', 'surveys_hr'))
$$;
REVOKE ALL ON FUNCTION may_move_deadline(text) FROM PUBLIC;

-- The 0076 and 0091 definitions plus, for the new rules: who may ('denied'), only later ('earlier'), `extended_from`.
CREATE OR REPLACE FUNCTION move_deadline(p_cycle uuid, p_actor text, p_closes timestamptz) RETURNS text
    LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp AS $$
DECLARE
    c cycle%ROWTYPE;
BEGIN
    SELECT * INTO c FROM cycle WHERE id = p_cycle FOR UPDATE;
    IF NOT FOUND THEN RETURN 'not_found'; END IF;
    IF c.real_run THEN RETURN 'real'; END IF;
    IF c.status <> 'launched' THEN RETURN 'status'; END IF;
    IF c.owner_rules AND NOT may_move_deadline(p_actor) THEN RETURN 'denied'; END IF;
    IF p_closes IS NULL OR p_closes <= now() THEN RETURN 'past'; END IF;
    IF c.owner_rules AND p_closes <= c.closes_at THEN RETURN 'earlier'; END IF;
    UPDATE cycle SET closes_at = p_closes,
           extended_from = CASE WHEN c.owner_rules THEN c.closes_at ELSE extended_from END WHERE id = p_cycle;
    UPDATE pulse_wave SET closes_on = (p_closes AT TIME ZONE 'Europe/Kyiv')::date WHERE cycle_id = p_cycle;
    INSERT INTO cycle_change (cycle_id, action, actor, detail) VALUES (p_cycle, 'deadline', p_actor,
        coalesce(to_char(c.closes_at AT TIME ZONE 'Europe/Kyiv', 'YYYY-MM-DD HH24:MI'), '-') || ' -> '
        || to_char(p_closes AT TIME ZONE 'Europe/Kyiv', 'YYYY-MM-DD HH24:MI'));
    RETURN 'ok';
END $$;

CREATE OR REPLACE FUNCTION move_real_deadline(p_cycle uuid, p_actor text, p_closes timestamptz, p_name text) RETURNS text
    LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp AS $$
DECLARE
    c cycle%ROWTYPE;
BEGIN
    SELECT * INTO c FROM cycle WHERE id = p_cycle FOR UPDATE;
    IF NOT FOUND THEN RETURN 'not_found'; END IF;
    IF NOT c.real_run OR c.status <> 'launched' THEN RETURN 'status'; END IF;
    IF c.owner_rules AND NOT may_move_deadline(p_actor) THEN RETURN 'denied'; END IF;
    IF p_name IS DISTINCT FROM c.name THEN RETURN 'name'; END IF;
    IF p_closes IS NULL
       OR p_closes < ((date_trunc('day', now() AT TIME ZONE 'Europe/Kyiv') + interval '1 day') AT TIME ZONE 'Europe/Kyiv')
    THEN RETURN 'too_early'; END IF;
    IF p_closes <= c.closes_at THEN RETURN 'earlier'; END IF;  -- no date yet: the comparison is NULL, not refused
    IF p_closes > now() + interval '180 days' THEN RETURN 'too_far'; END IF;  -- 'infinity' too
    UPDATE cycle SET closes_at = p_closes,
           extended_from = CASE WHEN c.owner_rules THEN c.closes_at ELSE extended_from END WHERE id = p_cycle;
    INSERT INTO cycle_change (cycle_id, action, actor, detail) VALUES (p_cycle, 'deadline', p_actor,
        coalesce(to_char(c.closes_at AT TIME ZONE 'Europe/Kyiv', 'YYYY-MM-DD HH24:MI'), '-') || ' -> '
        || to_char(p_closes AT TIME ZONE 'Europe/Kyiv', 'YYYY-MM-DD HH24:MI'));
    RETURN 'ok';
END $$;

-- The web role changes the date of a launched cycle with the new rules through those two functions only (0091 had this
-- for real cycles).
CREATE OR REPLACE FUNCTION cycle_real_deadline_door() RETURNS trigger LANGUAGE plpgsql
    SET search_path = pg_catalog, public, pg_temp AS $$
BEGIN
    IF current_user = 'surveys_web' THEN
        RAISE EXCEPTION 'the deadline of this launched cycle is moved by move_deadline or move_real_deadline only';
    END IF;
    RETURN NEW;
END $$;
DROP TRIGGER cycle_real_deadline_door ON cycle;
CREATE TRIGGER cycle_real_deadline_door BEFORE UPDATE OF closes_at ON cycle FOR EACH ROW
    WHEN ((OLD.real_run OR OLD.owner_rules) AND OLD.status = 'launched' AND NEW.closes_at IS DISTINCT FROM OLD.closes_at)
    EXECUTE FUNCTION cycle_real_deadline_door();

-- The 0076 definitions: a test cycle with the new rules is closed by an administrator, like a real one.
CREATE OR REPLACE FUNCTION due_cycles() RETURNS SETOF uuid
    LANGUAGE sql SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp AS $$
    SELECT id FROM cycle WHERE status = 'launched' AND NOT real_run AND NOT owner_rules AND closes_at IS NOT NULL
       AND closes_at > launched_at AND closes_at <= now() - interval '1 minute'
$$;

CREATE OR REPLACE FUNCTION close_due_cycle(p_cycle uuid) RETURNS boolean
    LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp AS $$
BEGIN
    UPDATE cycle SET status = 'closed' WHERE id = p_cycle AND status = 'launched' AND NOT real_run AND NOT owner_rules
       AND closes_at IS NOT NULL AND closes_at > launched_at AND closes_at <= now() - interval '1 minute';
    IF NOT FOUND THEN RETURN false; END IF;
    UPDATE cycle_role_key SET sign_private_key_enc = NULL WHERE cycle_id = p_cycle;
    INSERT INTO cycle_change (cycle_id, action, actor) VALUES (p_cycle, 'auto_close', 'system:deadline');
    RETURN true;
END $$;
