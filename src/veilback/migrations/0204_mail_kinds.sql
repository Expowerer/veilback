-- Migration 0204 (letters: choose your colleagues, approve the list, few forms are filled in, a report is available).
-- No BEGIN/COMMIT (the applier wraps the file).
DO $$
DECLARE
    def text;
    newdef text;
BEGIN
    SELECT pg_get_constraintdef(oid) INTO def FROM pg_constraint
     WHERE conname = 'notify_outbox_kind_check' AND conrelid = 'notify_outbox'::regclass;
    newdef := regexp_replace(def, '\]\)\)\)\s*$',
        ', ''choose_peers''::text, ''approve_list''::text, ''low_participation''::text, ''report_received''::text])))');
    IF def IS NULL OR newdef = def THEN
        RAISE EXCEPTION 'notify_outbox_kind_check has an unexpected shape: %', def;
    END IF;
    ALTER TABLE notify_outbox DROP CONSTRAINT notify_outbox_kind_check;
    EXECUTE 'ALTER TABLE notify_outbox ADD CONSTRAINT notify_outbox_kind_check ' || newdef;
END $$;

-- When the choice of colleagues was opened in a draft. A draft opened before this migration has no row and gets no letter
-- until the choice is closed and opened again: an upgrade sends no mail by itself.
CREATE TABLE peer_choice_open (
    cycle_id  uuid PRIMARY KEY REFERENCES cycle (id) ON DELETE CASCADE,
    opened_at timestamptz NOT NULL DEFAULT now()
);

CREATE FUNCTION peer_choice_note() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER
    SET search_path = pg_catalog, public, pg_temp AS $$
BEGIN
    IF NEW.peers_open THEN
        INSERT INTO peer_choice_open (cycle_id) VALUES (NEW.id) ON CONFLICT DO NOTHING;
    ELSE
        DELETE FROM peer_choice_open WHERE cycle_id = NEW.id;
    END IF;
    RETURN NULL;
END $$;
REVOKE ALL ON FUNCTION peer_choice_note() FROM PUBLIC;
CREATE TRIGGER peer_choice_note_new AFTER INSERT ON cycle FOR EACH ROW
    WHEN (NEW.kind = '360' AND NEW.status = 'draft' AND NEW.peers_open) EXECUTE FUNCTION peer_choice_note();
CREATE TRIGGER peer_choice_note_changed AFTER UPDATE OF peers_open ON cycle FOR EACH ROW
    WHEN (NEW.kind = '360' AND NEW.status = 'draft' AND NEW.peers_open IS DISTINCT FROM OLD.peers_open)
    EXECUTE FUNCTION peer_choice_note();

-- The two letters below concern who will be asked, never anything about answers. A draft counts while its choice is open,
-- a launched cycle only with the new rules, for a held list and before the deadline.
-- `stage`: the status of the cycle. One row = a reviewed person who has not entered their list.
CREATE FUNCTION peer_choice_waiting() RETURNS TABLE (cycle_id uuid, email text, stage text)
    LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp AS $$
    SELECT DISTINCT c.id, lower(s.reviewee), c.status
      FROM cycle c
      JOIN participant s ON s.cycle_id = c.id AND s.role = 'self'
      JOIN directory d ON lower(d.work_email) = lower(s.reviewee)
      LEFT JOIN peer_list l ON l.cycle_id = c.id AND l.reviewee = lower(s.reviewee)
     WHERE c.kind = '360' AND c.peers_open AND c.reviewer_mode <> 'admin' AND c.archived_at IS NULL
       AND l.entered_at IS NULL AND l.approved_at IS NULL
       AND ((c.status = 'draft' AND EXISTS (SELECT 1 FROM peer_choice_open o WHERE o.cycle_id = c.id))
            OR (c.status = 'launched' AND c.owner_rules AND l.held AND (c.closes_at IS NULL OR c.closes_at > now())
                AND (NOT c.real_run OR EXISTS (SELECT 1 FROM cycle_code_announced a WHERE a.cycle_id = c.id))))
       AND NOT EXISTS (SELECT 1 FROM cycle_cancel_request q WHERE q.cycle_id = c.id)
$$;

-- Whoever has a list to approve. `p_new`: only for a list entered at least an hour ago (nobody is written to in the
-- middle of somebody's choosing) and after their last letter about lists of this cycle; without it, who still has one.
CREATE FUNCTION peer_approval_waiting(p_new boolean) RETURNS TABLE (cycle_id uuid, email text)
    LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp AS $$
    SELECT DISTINCT c.id, lower(b.work_email)
      FROM peer_list l JOIN cycle c ON c.id = l.cycle_id
      JOIN directory b ON lower(b.work_email)
           = lower(CASE WHEN c.reviewer_mode = 'approver' THEN c.peer_approver ELSE cycle_manager_of(c.id, l.reviewee) END)
     WHERE c.kind = '360' AND c.peers_open AND c.reviewer_mode <> 'admin' AND c.archived_at IS NULL
       AND lower(b.work_email) <> l.reviewee
       AND l.entered_at IS NOT NULL AND (l.approved_at IS NULL OR l.entered_at > l.approved_at)
       AND ((c.status = 'draft' AND EXISTS (SELECT 1 FROM peer_choice_open o WHERE o.cycle_id = c.id)
                AND EXISTS (SELECT 1 FROM participant p WHERE p.cycle_id = c.id AND p.role = 'peer' AND NOT p.approved
                                                          AND lower(p.reviewee) = l.reviewee))
            OR (c.status = 'launched' AND c.owner_rules AND l.held AND (c.closes_at IS NULL OR c.closes_at > now())
                AND (NOT c.real_run OR EXISTS (SELECT 1 FROM cycle_code_announced a WHERE a.cycle_id = c.id))))
       AND (NOT p_new OR (l.entered_at <= now() - interval '1 hour'
            AND l.entered_at > coalesce((SELECT max(o.created_at) FROM notify_outbox o WHERE o.cycle_id = c.id
                                      AND o.recipient = lower(b.work_email) AND o.kind IN ('lists_wait', 'approve_list')),
                                   '-infinity')))
       AND NOT EXISTS (SELECT 1 FROM cycle_cancel_request q WHERE q.cycle_id = c.id)
$$;
REVOKE ALL ON FUNCTION peer_choice_waiting(), peer_approval_waiting(boolean) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION peer_choice_waiting(), peer_approval_waiting(boolean) TO surveys_notify;

-- The 0185 definition with the manager the cycle names (0195), who is the one that may approve: the letter at the launch
-- goes to them too. A cycle launched before the new rules keeps the directory's manager (`cycle_manager_of`).
CREATE OR REPLACE FUNCTION peer_list_deciders(p_cycle uuid) RETURNS TABLE (email text) LANGUAGE sql STABLE SECURITY DEFINER
    SET search_path = pg_catalog, public, pg_temp AS $$
    SELECT DISTINCT lower(b.work_email)
      FROM peer_list h JOIN cycle c ON c.id = h.cycle_id
      JOIN directory b ON lower(b.work_email)
           = lower(CASE WHEN c.reviewer_mode = 'approver' THEN c.peer_approver ELSE cycle_manager_of(c.id, h.reviewee) END)
     WHERE h.cycle_id = p_cycle AND h.held AND c.status = 'launched' AND (c.closes_at IS NULL OR c.closes_at > now())
       AND c.peers_open AND c.reviewer_mode <> 'admin' AND lower(b.work_email) <> h.reviewee
       AND NOT EXISTS (SELECT 1 FROM cycle_cancel_request q WHERE q.cycle_id = c.id)
$$;
