-- Migration 0350 (a running real cycle is stopped by two people). No BEGIN/COMMIT (the applier wraps the file).
--
-- HR of the cycle's list asks with a reason; a different person confirms: another one of that list, or the security
-- owner (the second confirmer of 0325). A confirmed stop is the cancel of 0076: the cycle closes, its signing keys go,
-- `cycle_cancel_request` keeps every opening and report out, and the job destroys the answers unread (the abandon of
-- C4). For a stopped real cycle no number of answers is published. It cannot be undone.
CREATE TABLE cycle_stop_request (
    cycle_id         uuid PRIMARY KEY REFERENCES cycle ON DELETE CASCADE,
    reason           text NOT NULL CHECK (length(btrim(reason)) BETWEEN 1 AND 500),
    requested_by     text NOT NULL,
    requested_person text NOT NULL,
    requested_at     timestamptz NOT NULL DEFAULT now(),
    confirmed_by     text,  -- NULL = only asked for, the cycle runs as before
    confirmed_at     timestamptz,
    CHECK ((confirmed_by IS NULL) = (confirmed_at IS NULL))
);
GRANT SELECT (cycle_id, confirmed_at) ON cycle_stop_request TO surveys_notify;
GRANT SELECT (cycle_id), DELETE ON cycle_stop_request TO surveys_retention;

-- 'hr' = may ask, and confirm somebody else's request (HR right and on this cycle's HR list); 'security' = may only
-- confirm; NULL = nothing.
CREATE FUNCTION cycle_stop_right(p_actor text, p_cycle uuid) RETURNS text
    LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp AS $$
    SELECT CASE
        WHEN EXISTS (SELECT 1 FROM cycle_hr_viewer v WHERE v.cycle_id = p_cycle
                        AND v.person_key = rule_person(p_actor, 'surveys_hr')) THEN 'hr'
        WHEN rule_person(p_actor, 'surveys_security') IS NOT NULL AND rule_person(p_actor, 'surveys_admin') IS NULL
         AND rule_person(p_actor, 'surveys_hr') IS NULL THEN 'security'
    END
$$;

-- Why this cycle cannot be stopped now: NULL = it can. Holds the cycle against a close meanwhile.
CREATE FUNCTION cycle_stop_closed(p_cycle uuid) RETURNS text
    LANGUAGE plpgsql SET search_path = pg_catalog, public, pg_temp AS $$
DECLARE
    c cycle%ROWTYPE;
BEGIN
    SELECT * INTO c FROM cycle WHERE id = p_cycle FOR UPDATE;
    IF NOT FOUND OR c.kind <> '360' OR NOT c.real_run OR c.status <> 'launched'
       OR EXISTS (SELECT 1 FROM cycle_cancel_request q WHERE q.cycle_id = p_cycle)
       OR EXISTS (SELECT 1 FROM report r WHERE r.cycle_id = p_cycle)
       OR EXISTS (SELECT 1 FROM published_counts p WHERE p.cycle_id = p_cycle AND p.destroyed > 0) THEN
        RETURN 'status';
    END IF;
    IF c.closes_at <= clock_timestamp() THEN
        RETURN 'deadline';
    END IF;
    RETURN NULL;
END $$;

-- Call both under the transition lock. Codes: ok, denied, status, deadline, name, reason, twice.
CREATE FUNCTION ask_cycle_stop(p_cycle uuid, p_actor text, p_name text, p_reason text) RETURNS text
    LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp AS $$
DECLARE
    code text;
BEGIN
    IF coalesce(current_setting('surveys.act_as', true), '') <> ''
       OR cycle_stop_right(p_actor, p_cycle) IS DISTINCT FROM 'hr' THEN
        RETURN 'denied';
    END IF;
    code := cycle_stop_closed(p_cycle);
    IF code IS NOT NULL THEN
        RETURN code;
    END IF;
    IF p_name IS DISTINCT FROM (SELECT c.name FROM cycle c WHERE c.id = p_cycle) THEN RETURN 'name'; END IF;
    IF p_reason IS NULL OR length(btrim(p_reason)) NOT BETWEEN 1 AND 500 THEN RETURN 'reason'; END IF;
    INSERT INTO cycle_stop_request (cycle_id, reason, requested_by, requested_person)
        VALUES (p_cycle, btrim(p_reason), lower(p_actor), rule_person(p_actor, 'surveys_hr'))
        ON CONFLICT DO NOTHING;
    IF NOT FOUND THEN RETURN 'twice'; END IF;
    INSERT INTO cycle_change (cycle_id, action, actor, detail)
        VALUES (p_cycle, 'stop_ask', lower(p_actor), btrim(p_reason));
    RETURN 'ok';
END $$;

-- p_yes false takes the request away (the asker may do that too). Codes: ok, denied, changed, own, status, deadline.
CREATE FUNCTION decide_cycle_stop(p_cycle uuid, p_actor text, p_yes boolean) RETURNS text
    LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp AS $$
DECLARE
    q    cycle_stop_request%ROWTYPE;
    who  text;
    code text;
BEGIN
    IF coalesce(current_setting('surveys.act_as', true), '') <> '' OR cycle_stop_right(p_actor, p_cycle) IS NULL THEN
        RETURN 'denied';
    END IF;
    who := coalesce(rule_person(p_actor, 'surveys_hr'), rule_person(p_actor, 'surveys_security'));
    code := cycle_stop_closed(p_cycle);
    SELECT * INTO q FROM cycle_stop_request WHERE cycle_id = p_cycle FOR UPDATE;
    IF NOT FOUND OR q.confirmed_at IS NOT NULL THEN RETURN 'changed'; END IF;
    IF NOT p_yes THEN
        DELETE FROM cycle_stop_request WHERE cycle_id = p_cycle;
        INSERT INTO cycle_change (cycle_id, action, actor) VALUES (p_cycle, 'stop_refuse', lower(p_actor));
        RETURN 'ok';
    END IF;
    IF q.requested_person = who THEN RETURN 'own'; END IF;
    IF code IS NOT NULL THEN RETURN code; END IF;
    UPDATE cycle SET status = 'closed' WHERE id = p_cycle;  -- C5: signing private keys deleted in the same step
    UPDATE cycle_role_key SET sign_private_key_enc = NULL WHERE cycle_id = p_cycle;
    UPDATE cycle_stop_request SET confirmed_by = lower(p_actor), confirmed_at = now() WHERE cycle_id = p_cycle;
    INSERT INTO cycle_cancel_request (cycle_id, requested_by, reason) VALUES (p_cycle, q.requested_by, q.reason);
    INSERT INTO cycle_change (cycle_id, action, actor, detail) VALUES (p_cycle, 'cancel_request', lower(p_actor), q.reason);
    RETURN 'ok';
END $$;

-- The running and the stopped real cycles this person has a say in.
CREATE FUNCTION cycle_stop_list(p_actor text)
    RETURNS TABLE (cycle_id uuid, name text, closes_at timestamptz, may text, reason text, requested_by text,
                   mine boolean, stopped boolean)
    LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp AS $$
    SELECT c.id, c.name, c.closes_at, x.may, s.reason, s.requested_by,
           coalesce(s.requested_person = coalesce(rule_person(p_actor, 'surveys_hr'),
                                                  rule_person(p_actor, 'surveys_security')), false),
           s.confirmed_at IS NOT NULL
      FROM cycle c
      CROSS JOIN LATERAL (SELECT cycle_stop_right(p_actor, c.id) AS may) x
      LEFT JOIN cycle_stop_request s ON s.cycle_id = c.id
     WHERE c.kind = '360' AND c.real_run AND x.may IS NOT NULL
       AND (s.confirmed_at IS NOT NULL
            OR (c.status = 'launched' AND c.closes_at > now() AND (x.may = 'hr' OR s.cycle_id IS NOT NULL)
                AND NOT EXISTS (SELECT 1 FROM cycle_cancel_request q WHERE q.cycle_id = c.id)))
     ORDER BY c.launched_at DESC NULLS LAST, c.id
$$;

-- Who is told that a stop waits for them: whoever can confirm it now, never who asked. `day` = when it was asked for,
-- so one letter goes out and none is repeated.
CREATE FUNCTION cycle_stop_waiting() RETURNS TABLE (cycle_id uuid, email text, day date)
    LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp AS $$
    SELECT s.cycle_id, w.who, (s.requested_at AT TIME ZONE 'Europe/Kyiv')::date
      FROM cycle_stop_request s
      JOIN cycle c ON c.id = s.cycle_id
     CROSS JOIN LATERAL (
            SELECT lower(d.work_email) FROM cycle_hr_viewer v JOIN directory d ON d.person_key = v.person_key
             WHERE v.cycle_id = c.id
             UNION SELECT lower(d.work_email) FROM directory_grant g JOIN directory d ON d.person_key = g.person_key
                    WHERE g.scope = 'surveys_security') w(who)
     WHERE s.confirmed_at IS NULL AND c.status = 'launched' AND c.closes_at > clock_timestamp()
       AND NOT EXISTS (SELECT 1 FROM cycle_cancel_request q WHERE q.cycle_id = c.id)
       AND w.who IS NOT NULL AND cycle_stop_right(w.who, c.id) IS NOT NULL
       AND coalesce(rule_person(w.who, 'surveys_hr'), rule_person(w.who, 'surveys_security')) <> s.requested_person
$$;

-- Who had an invitation of this cycle, once it is stopped: the start letter went out, or an outside reviewer.
CREATE FUNCTION cycle_stop_invited(p_cycle uuid) RETURNS SETOF text
    LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp AS $$
    SELECT x.email FROM (
        SELECT o.recipient AS email FROM notify_outbox o
         WHERE o.cycle_id = p_cycle AND o.kind = 'launched' AND o.status IN ('sent', 'dropped_dev')
        UNION
        SELECT e.email FROM external_reviewer e
         WHERE e.cycle_id = p_cycle AND EXISTS (SELECT 1 FROM participant p WHERE p.cycle_id = p_cycle
                                                    AND lower(p.reviewer) = e.email AND p.approved)
    ) x
     WHERE EXISTS (SELECT 1 FROM cycle_stop_request s WHERE s.cycle_id = p_cycle AND s.confirmed_at IS NOT NULL)
$$;

-- The 0076 list plus the real cycles two people stopped. Every other real cycle stays out.
CREATE OR REPLACE FUNCTION pending_cycle_cancellations() RETURNS TABLE (cycle_id uuid, actor text)
    LANGUAGE sql SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp AS $$
    SELECT r.cycle_id, r.requested_by FROM cycle_cancel_request r JOIN cycle c ON c.id = r.cycle_id
     WHERE c.status = 'closed' AND EXISTS (SELECT 1 FROM cycle_flushed f WHERE f.cycle_id = r.cycle_id)
       AND (NOT c.real_run OR EXISTS (SELECT 1 FROM cycle_stop_request s
                                       WHERE s.cycle_id = r.cycle_id AND s.confirmed_at IS NOT NULL))
$$;

CREATE FUNCTION cycle_stopped(p_cycle uuid) RETURNS boolean
    LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp AS $$
    SELECT EXISTS (SELECT 1 FROM cycle_stop_request s WHERE s.cycle_id = p_cycle AND s.confirmed_at IS NOT NULL)
$$;

-- The retention periods of participation and receipts count from here; a stopped cycle publishes no count to stamp it.
CREATE FUNCTION cycle_stop_aged() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER
    SET search_path = pg_catalog, public, pg_temp AS $$
BEGIN
    INSERT INTO cycle_aggregation_time (cycle_id) VALUES (NEW.id) ON CONFLICT DO NOTHING;
    RETURN NEW;
END $$;
CREATE TRIGGER cycle_stop_aged AFTER UPDATE OF status ON cycle FOR EACH ROW
    WHEN (NEW.status = 'abandoned' AND NEW.real_run) EXECUTE FUNCTION cycle_stop_aged();

DO $$
DECLARE
    def text;
    newdef text;
BEGIN
    SELECT pg_get_constraintdef(oid) INTO def FROM pg_constraint
     WHERE conname = 'notify_outbox_kind_check' AND conrelid = 'notify_outbox'::regclass;
    newdef := regexp_replace(def, '\]\)\)\)\s*$', ', ''cycle_stopped''::text, ''cycle_stop_wait''::text])))');
    IF def IS NULL OR newdef = def THEN
        RAISE EXCEPTION 'notify_outbox_kind_check has an unexpected shape: %', def;
    END IF;
    ALTER TABLE notify_outbox DROP CONSTRAINT notify_outbox_kind_check;
    EXECUTE 'ALTER TABLE notify_outbox ADD CONSTRAINT notify_outbox_kind_check ' || newdef;
END $$;

REVOKE ALL ON FUNCTION cycle_stop_right(text, uuid), cycle_stop_closed(uuid), ask_cycle_stop(uuid, text, text, text),
    decide_cycle_stop(uuid, text, boolean), cycle_stop_list(text), cycle_stop_invited(uuid), cycle_stopped(uuid), cycle_stop_waiting(),
    cycle_stop_aged() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION ask_cycle_stop(uuid, text, text, text), decide_cycle_stop(uuid, text, boolean),
    cycle_stop_list(text) TO surveys_web;
GRANT EXECUTE ON FUNCTION cycle_stop_invited(uuid), cycle_stop_waiting() TO surveys_notify;
GRANT EXECUTE ON FUNCTION cycle_stopped(uuid) TO surveys_aggregate;
