-- Migration 0091 (move the deadline of a launched REAL cycle). No BEGIN/COMMIT (the applier wraps the file).
--
-- `move_deadline` (0076) keeps refusing a real cycle. A real cycle has its own door with stricter rules, because people
-- answer against the announced date: the date only moves LATER, never to before tomorrow (Kyiv), and the caller types the
-- cycle's name. A first date (the cycle had none) obeys the same "not before tomorrow". Nothing closes a real cycle by
-- itself (`due_cycles` leaves it out), so this writes the date and the audit row and touches no key and no answer.
-- Every function returns a short code; 'ok' is the only success.
CREATE FUNCTION move_real_deadline(p_cycle uuid, p_actor text, p_closes timestamptz, p_name text) RETURNS text
    LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp AS $$
DECLARE
    c cycle%ROWTYPE;
BEGIN
    SELECT * INTO c FROM cycle WHERE id = p_cycle FOR UPDATE;
    IF NOT FOUND THEN RETURN 'not_found'; END IF;
    IF NOT c.real_run OR c.status <> 'launched' THEN RETURN 'status'; END IF;
    IF p_name IS DISTINCT FROM c.name THEN RETURN 'name'; END IF;
    IF p_closes IS NULL
       OR p_closes < ((date_trunc('day', now() AT TIME ZONE 'Europe/Kyiv') + interval '1 day') AT TIME ZONE 'Europe/Kyiv')
    THEN RETURN 'too_early'; END IF;
    IF p_closes <= c.closes_at THEN RETURN 'earlier'; END IF;  -- no date yet: the comparison is NULL, not refused
    UPDATE cycle SET closes_at = p_closes WHERE id = p_cycle;
    INSERT INTO cycle_change (cycle_id, action, actor, detail) VALUES (p_cycle, 'deadline', p_actor,
        coalesce(to_char(c.closes_at AT TIME ZONE 'Europe/Kyiv', 'YYYY-MM-DD HH24:MI'), '-') || ' -> '
        || to_char(p_closes AT TIME ZONE 'Europe/Kyiv', 'YYYY-MM-DD HH24:MI'));
    RETURN 'ok';
END $$;
REVOKE ALL ON FUNCTION move_real_deadline(uuid, text, timestamptz, text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION move_real_deadline(uuid, text, timestamptz, text) TO surveys_web;
