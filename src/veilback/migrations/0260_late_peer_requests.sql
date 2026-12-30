-- Migration 0260 (add colleagues to a launched list: ask, then approve). No BEGIN/COMMIT (the applier wraps the file).
--
-- A list of colleagues is fixed at launch. Colleagues can still be ADDED until the deadline: whoever works on the list
-- asks, the manager (in mode `approver` the person named there) approves; HR or the additional approver chosen in the
-- cycle settings may approve instead. An administrator of the cycle has no right here as such, and nobody approves their
-- own list. Nothing enters the cycle before the approval. The approval goes through add_reviewers_after_launch (0087), so the threshold of
-- the group rises by one with each colleague and every addition is audited. Nothing is removed after launch: who may be
-- removed would tell who has not answered.

ALTER TABLE cycle ADD COLUMN late_approver text CHECK (late_approver = lower(late_approver));
COMMENT ON COLUMN cycle.late_approver IS 'one more person who may approve colleagues added after the launch';

CREATE TABLE late_peer_request (
    cycle_id     uuid NOT NULL REFERENCES cycle (id) ON DELETE CASCADE,
    reviewee     text NOT NULL CHECK (reviewee = lower(reviewee)),
    reviewer     text NOT NULL CHECK (reviewer = lower(reviewer)),
    requested_by text NOT NULL,
    requested_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (cycle_id, reviewee, reviewer)
);
GRANT SELECT ON late_peer_request TO surveys_web;  -- writes go through the functions below
GRANT SELECT (cycle_id), DELETE ON late_peer_request TO surveys_retention;

-- What may this person do with the list of this reviewee? 'manager', 'approver', 'extra', 'hr' = ask and approve;
-- 'self' = ask only; NULL = nothing. Nobody approves their own list.
CREATE FUNCTION late_peer_right(p_cycle uuid, p_reviewee text, p_actor text) RETURNS text
    LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp AS $$
DECLARE
    c cycle%ROWTYPE;
    who text := lower(trim(p_reviewee));
    me text := lower(trim(p_actor));
BEGIN
    SELECT * INTO c FROM cycle WHERE id = p_cycle;
    IF NOT FOUND OR c.kind <> '360' OR c.status <> 'launched' THEN
        RETURN NULL;
    END IF;
    IF who = me THEN
        RETURN CASE WHEN c.reviewer_mode IN ('employee', 'approver') AND c.peers_open THEN 'self' END;
    END IF;
    IF c.reviewer_mode = 'approver' AND lower(c.peer_approver) = me THEN
        RETURN 'approver';
    END IF;
    IF c.reviewer_mode NOT IN ('admin', 'approver') AND cycle_manager_of(p_cycle, who) = me THEN
        RETURN 'manager';
    END IF;
    IF c.late_approver = me AND EXISTS (SELECT 1 FROM directory d WHERE lower(d.work_email) = me) THEN
        RETURN 'extra';
    END IF;
    RETURN CASE WHEN c.owner_rules AND EXISTS (SELECT 1 FROM directory_grant g JOIN directory d
                     ON d.person_key = g.person_key WHERE lower(d.work_email) = me AND g.scope = 'surveys_hr')
                THEN 'hr' END;
END $$;
REVOKE ALL ON FUNCTION late_peer_right(uuid, text, text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION late_peer_right(uuid, text, text) TO surveys_web;

-- Why nothing can be added to this list now: NULL = it can.
CREATE FUNCTION late_peer_closed(p_cycle uuid, p_reviewee text) RETURNS text
    LANGUAGE sql VOLATILE SET search_path = pg_catalog, public, pg_temp AS $$
    SELECT CASE
        WHEN NOT EXISTS (SELECT 1 FROM cycle c WHERE c.id = p_cycle AND c.status = 'launched')
          OR EXISTS (SELECT 1 FROM cycle_cancel_request q WHERE q.cycle_id = p_cycle)
          OR NOT EXISTS (SELECT 1 FROM participant s WHERE s.cycle_id = p_cycle AND s.role = 'self'
                           AND lower(s.reviewee) = lower(p_reviewee)) THEN 'status'
        WHEN EXISTS (SELECT 1 FROM cycle c WHERE c.id = p_cycle AND c.closes_at <= clock_timestamp()) THEN 'deadline'
        -- a list that still waits for its approval is changed on itself and goes out whole (0150)
        WHEN EXISTS (SELECT 1 FROM peer_list l WHERE l.cycle_id = p_cycle AND l.reviewee = lower(p_reviewee) AND l.held)
            THEN 'held'
    END
$$;
REVOKE ALL ON FUNCTION late_peer_closed(uuid, text) FROM PUBLIC;

-- All the names or none. Codes: ok, denied, status, deadline, held, empty, people, conflict, twice, peers.
CREATE FUNCTION request_late_peers(p_cycle uuid, p_reviewee text, p_reviewers text[], p_actor text, p_max integer)
    RETURNS text LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp AS $$
DECLARE
    who text := lower(trim(p_reviewee));
    me text := lower(trim(p_actor));
    wanted text[];
    code text;
BEGIN
    PERFORM 1 FROM cycle WHERE id = p_cycle FOR UPDATE;
    IF late_peer_right(p_cycle, who, me) IS NULL THEN
        RETURN 'denied';
    END IF;
    code := late_peer_closed(p_cycle, who);
    IF code IS NOT NULL THEN
        RETURN code;
    END IF;
    SELECT coalesce(array_agg(DISTINCT lower(trim(x))), '{}') INTO wanted FROM unnest(p_reviewers) x WHERE trim(x) <> '';
    IF wanted = '{}' THEN
        RETURN 'empty';
    END IF;
    IF who = ANY (wanted) OR EXISTS (SELECT 1 FROM unnest(wanted) x WHERE NOT EXISTS (
            SELECT 1 FROM directory d WHERE lower(d.work_email) = x) OR EXISTS (
            SELECT 1 FROM external_reviewer e WHERE e.cycle_id = p_cycle AND e.email = x)) THEN
        RETURN 'people';
    END IF;
    IF EXISTS (SELECT 1 FROM unnest(wanted) x WHERE peer_conflict(p_cycle, who, x)) THEN
        RETURN 'conflict';
    END IF;
    IF EXISTS (SELECT 1 FROM unnest(wanted) x WHERE EXISTS (
                   SELECT 1 FROM participant p WHERE p.cycle_id = p_cycle AND lower(p.reviewee) = who
                      AND lower(p.reviewer) = x)
               OR EXISTS (SELECT 1 FROM late_peer_request r WHERE r.cycle_id = p_cycle AND r.reviewee = who
                             AND r.reviewer = x)) THEN
        RETURN 'twice';
    END IF;
    IF (SELECT count(*) FROM (
            SELECT lower(p.reviewer) FROM participant p WHERE p.cycle_id = p_cycle AND p.role = 'peer'
                AND lower(p.reviewee) = who
            UNION SELECT r.reviewer FROM late_peer_request r WHERE r.cycle_id = p_cycle AND r.reviewee = who
            UNION SELECT unnest(wanted)) every) > p_max THEN
        RETURN 'peers';
    END IF;
    INSERT INTO late_peer_request (cycle_id, reviewee, reviewer, requested_by)
    SELECT p_cycle, who, x, me FROM unnest(wanted) x;
    INSERT INTO cycle_audit (cycle_id, action, actor, detail)
    VALUES (p_cycle, 'participants', me,
            left('late colleagues asked for (' || cardinality(wanted) || '): ' || who, 200));
    RETURN 'ok';
END $$;
REVOKE ALL ON FUNCTION request_late_peers(uuid, text, text[], text, integer) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION request_late_peers(uuid, text, text[], text, integer) TO surveys_web;

-- All the ticked requests or none. A refusal of add_reviewers_after_launch (SV401) undoes the whole call.
CREATE FUNCTION approve_late_peers(p_cycle uuid, p_reviewee text, p_reviewers text[], p_actor text, p_max integer)
    RETURNS text LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp AS $$
DECLARE
    who text := lower(trim(p_reviewee));
    me text := lower(trim(p_actor));
    wanted text[];
    one text;
    code text;
BEGIN
    PERFORM 1 FROM cycle WHERE id = p_cycle FOR UPDATE;
    IF coalesce(late_peer_right(p_cycle, who, me), 'self') = 'self' THEN
        RETURN 'denied';
    END IF;
    code := late_peer_closed(p_cycle, who);
    IF code IS NOT NULL THEN
        RETURN code;
    END IF;
    SELECT coalesce(array_agg(DISTINCT lower(trim(x))), '{}') INTO wanted FROM unnest(p_reviewers) x WHERE trim(x) <> '';
    IF wanted = '{}' THEN
        RETURN 'empty';
    END IF;
    IF EXISTS (SELECT 1 FROM unnest(wanted) x WHERE NOT EXISTS (SELECT 1 FROM late_peer_request r
                    WHERE r.cycle_id = p_cycle AND r.reviewee = who AND r.reviewer = x)) THEN
        RETURN 'changed';
    END IF;
    IF EXISTS (SELECT 1 FROM unnest(wanted) x WHERE peer_conflict(p_cycle, who, x)) THEN
        RETURN 'conflict';
    END IF;
    FOREACH one IN ARRAY wanted LOOP
        PERFORM add_reviewers_after_launch(p_cycle, who, ARRAY[one], ARRAY['peer'], false, me, p_max);
        DELETE FROM late_peer_request WHERE cycle_id = p_cycle AND reviewee = who AND reviewer = one;
    END LOOP;
    RETURN 'ok';
END $$;
REVOKE ALL ON FUNCTION approve_late_peers(uuid, text, text[], text, integer) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION approve_late_peers(uuid, text, text[], text, integer) TO surveys_web;

-- A request not yet approved is taken back by who made it, or declined by who could approve it.
CREATE FUNCTION withdraw_late_peer(p_cycle uuid, p_reviewee text, p_reviewer text, p_actor text) RETURNS text
    LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp AS $$
DECLARE
    who text := lower(trim(p_reviewee));
    me text := lower(trim(p_actor));
    as_role text := late_peer_right(p_cycle, p_reviewee, p_actor);
BEGIN
    IF as_role IS NULL THEN
        RETURN 'denied';
    END IF;
    DELETE FROM late_peer_request WHERE cycle_id = p_cycle AND reviewee = who AND reviewer = lower(trim(p_reviewer))
       AND (as_role <> 'self' OR requested_by = me);
    IF NOT FOUND THEN
        RETURN 'changed';
    END IF;
    INSERT INTO cycle_audit (cycle_id, action, actor, detail)
    VALUES (p_cycle, 'participants', me, left('late colleague request withdrawn (' || as_role || '): ' || who, 200));
    RETURN 'ok';
END $$;
REVOKE ALL ON FUNCTION withdraw_late_peer(uuid, text, text, text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION withdraw_late_peer(uuid, text, text, text) TO surveys_web;

-- Who is told that a request waits: the one who approves it as the manager does (in mode `approver` the person named
-- there). HR and the additional approver see it on their home page. Whoever asked is not written to.
CREATE FUNCTION late_peer_waiting() RETURNS TABLE (cycle_id uuid, email text)
    LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp AS $$
    SELECT DISTINCT q.cycle_id, w.who
      FROM late_peer_request q
      JOIN cycle c ON c.id = q.cycle_id
     CROSS JOIN LATERAL (SELECT CASE c.reviewer_mode WHEN 'approver' THEN lower(c.peer_approver)
                                                     WHEN 'admin' THEN NULL
                                                     ELSE cycle_manager_of(c.id, q.reviewee) END AS who) w
     WHERE c.status = 'launched' AND (c.closes_at IS NULL OR c.closes_at > clock_timestamp())
       AND w.who IS NOT NULL AND w.who <> q.reviewee AND w.who <> q.requested_by
       AND NOT EXISTS (SELECT 1 FROM cycle_cancel_request x WHERE x.cycle_id = c.id)
$$;
REVOKE ALL ON FUNCTION late_peer_waiting() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION late_peer_waiting() TO surveys_notify;

-- The letter about it. It goes at most once a day for a cycle and a person.
DO $$
DECLARE
    def text;
    newdef text;
BEGIN
    SELECT pg_get_constraintdef(oid) INTO def FROM pg_constraint
     WHERE conname = 'notify_outbox_kind_check' AND conrelid = 'notify_outbox'::regclass;
    newdef := regexp_replace(def, '\]\)\)\)\s*$', ', ''late_wait''::text])))');
    IF def IS NULL OR newdef = def THEN
        RAISE EXCEPTION 'notify_outbox_kind_check has an unexpected shape: %', def;
    END IF;
    ALTER TABLE notify_outbox DROP CONSTRAINT notify_outbox_kind_check;
    EXECUTE 'ALTER TABLE notify_outbox ADD CONSTRAINT notify_outbox_kind_check ' || newdef;
END $$;

-- A request made while acting as somebody sends no letter (0218).
CREATE TRIGGER acted_mail_late AFTER INSERT ON late_peer_request FOR EACH ROW
    WHEN (coalesce(current_setting('surveys.act_as', true), '') <> '')
    EXECUTE FUNCTION acted_mail_mark('late_wait');
