-- Migration 0185 (lists of peers that wait after the launch are said aloud). No BEGIN/COMMIT (the applier wraps the file).
--
-- A list held by the launch (0150) ends silently with the deadline. The mail job asks two questions about a running cycle:
-- does a list still wait, and who decides on one. Never a name of a reviewed person, a number, or anything about answers:
-- a list waits for a decision about WHO is asked, and nobody on it has a form yet.
CREATE FUNCTION peer_list_deciders(p_cycle uuid) RETURNS TABLE (email text) LANGUAGE sql STABLE SECURITY DEFINER
    SET search_path = pg_catalog, public, pg_temp AS $$
    SELECT DISTINCT lower(b.work_email)
      FROM peer_list h JOIN cycle c ON c.id = h.cycle_id
      JOIN directory r ON lower(r.work_email) = h.reviewee
      JOIN directory b ON lower(b.work_email) = lower(CASE WHEN c.reviewer_mode = 'approver' THEN c.peer_approver ELSE r.manager_email END)
     WHERE h.cycle_id = p_cycle AND h.held AND c.status = 'launched' AND (c.closes_at IS NULL OR c.closes_at > now())
       AND c.peers_open AND c.reviewer_mode <> 'admin' AND lower(b.work_email) <> h.reviewee
       AND NOT EXISTS (SELECT 1 FROM cycle_cancel_request q WHERE q.cycle_id = c.id)
$$;
CREATE FUNCTION peer_lists_wait(p_cycle uuid) RETURNS boolean LANGUAGE sql STABLE SECURITY DEFINER
    SET search_path = pg_catalog, public, pg_temp AS $$
    SELECT EXISTS (SELECT 1 FROM peer_list h JOIN cycle c ON c.id = h.cycle_id
                     JOIN directory r ON lower(r.work_email) = h.reviewee
                    WHERE h.cycle_id = p_cycle AND h.held AND c.status = 'launched' AND (c.closes_at IS NULL OR c.closes_at > now())
                      AND NOT EXISTS (SELECT 1 FROM cycle_cancel_request q WHERE q.cycle_id = c.id))
$$;
REVOKE ALL ON FUNCTION peer_list_deciders(uuid), peer_lists_wait(uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION peer_list_deciders(uuid), peer_lists_wait(uuid) TO surveys_notify;

-- A person added by hand (0151) cannot sign in until the HR system has them, so a letter with a link is of no use to them.
GRANT SELECT (person_key, joined_at) ON manual_person TO surveys_notify;

DO $$
DECLARE
    def text;
    newdef text;
BEGIN
    SELECT pg_get_constraintdef(oid) INTO def FROM pg_constraint
     WHERE conname = 'notify_outbox_kind_check' AND conrelid = 'notify_outbox'::regclass;
    newdef := regexp_replace(def, '\]\)\)\)\s*$', ', ''lists_wait''::text])))');
    IF def IS NULL OR newdef = def THEN
        RAISE EXCEPTION 'notify_outbox_kind_check has an unexpected shape: %', def;
    END IF;
    ALTER TABLE notify_outbox DROP CONSTRAINT notify_outbox_kind_check;
    EXECUTE 'ALTER TABLE notify_outbox ADD CONSTRAINT notify_outbox_kind_check ' || newdef;
END $$;
