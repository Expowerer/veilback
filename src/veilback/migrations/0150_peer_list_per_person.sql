-- Migration 0150 (the list of peers is decided per person, also after the launch). No BEGIN/COMMIT (the applier wraps
-- the file).
--
-- 0085 closes the list of reviewers at the launch, because a reviewer added later could open a group that was to stay
-- hidden, or be told apart from the others of the group. Both reasons are about a group that GROWS. This migration keeps
-- them and lets a whole group come later:
--   * at the launch the list of a person with an undecided proposal (or, where people may choose, with nobody in it) is
--     HELD: none of its rows is approved, so none of these peers has a form, a ballot or a mail;
--   * a held list goes out once, whole, in one transaction (`approve_peer_list`), and is closed from then on exactly
--     like a list of the launch. Nobody of the group could answer before, so nobody in it is «early» or «late».
-- Cycles launched before this migration have no held list: nothing changes for them.

-- 1. Who entered and who approved a person's list. `held` and the approval are written by the two functions below only.
CREATE TABLE peer_list (
    cycle_id      uuid NOT NULL REFERENCES cycle (id) ON DELETE CASCADE,
    reviewee      text NOT NULL CHECK (reviewee = lower(reviewee)),
    prefilled     boolean NOT NULL DEFAULT false,  -- proposed from the person's last cycle
    entered_by    text,   -- NULL with `prefilled`: the person has not confirmed the proposal yet
    entered_role  text CHECK (entered_role IN ('self', 'manager', 'approver', 'hr')),
    entered_at    timestamptz,
    approved_by   text,
    approved_role text CHECK (approved_role IN ('manager', 'approver', 'hr')),
    approved_at   timestamptz,
    held          boolean NOT NULL DEFAULT false,
    PRIMARY KEY (cycle_id, reviewee)
);
GRANT SELECT, INSERT (cycle_id, reviewee, prefilled, entered_by, entered_role, entered_at),
      UPDATE (entered_by, entered_role, entered_at) ON peer_list TO surveys_web;
GRANT SELECT (cycle_id), DELETE ON peer_list TO surveys_retention;

-- It goes with the person's own row, like the rejections of 0098.
CREATE FUNCTION peer_list_forget() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER
    SET search_path = pg_catalog, public, pg_temp AS $$
BEGIN
    DELETE FROM peer_list WHERE cycle_id = OLD.cycle_id AND reviewee = lower(OLD.reviewee);
    RETURN NULL;
END $$;
REVOKE ALL ON FUNCTION peer_list_forget() FROM PUBLIC;
CREATE TRIGGER peer_list_forget AFTER DELETE ON participant
    FOR EACH ROW WHEN (OLD.role = 'self') EXECUTE FUNCTION peer_list_forget();

-- 2. Rule W4 in one place: one person never sits in two groups about the same person, and a manager and their direct
--    report are never peers. The directory counts only where the cycle names no manager for the lower of the two.
CREATE FUNCTION peer_conflict(p_cycle uuid, p_reviewee text, p_reviewer text) RETURNS boolean
    LANGUAGE sql STABLE SET search_path = pg_catalog, public, pg_temp AS $$
    SELECT EXISTS (SELECT 1 FROM directory d
                    WHERE ((lower(d.work_email) = lower(p_reviewee) AND lower(d.manager_email) = lower(p_reviewer))
                        OR (lower(d.work_email) = lower(p_reviewer) AND lower(d.manager_email) = lower(p_reviewee)))
                      AND NOT EXISTS (SELECT 1 FROM participant m WHERE m.cycle_id = p_cycle AND m.role = 'manager'
                                         AND lower(m.reviewee) = lower(d.work_email)))
        OR EXISTS (SELECT 1 FROM participant f
                    WHERE f.cycle_id = p_cycle AND f.role IN ('manager', 'manager2', 'report')
                      AND ((lower(f.reviewee) = lower(p_reviewee) AND lower(f.reviewer) = lower(p_reviewer))
                        OR (f.role = 'manager2' AND lower(f.reviewer) = lower(p_reviewee)
                            AND lower(f.reviewee) = lower(p_reviewer))))
$$;
REVOKE ALL ON FUNCTION peer_conflict(uuid, text, text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION peer_conflict(uuid, text, text) TO surveys_web;

-- 3. The launch holds the undecided lists. A BEFORE trigger: the cycle still reads as a draft, so 0085 lets the rows change.
--    An empty list is held only where people were asked to choose (`peers_open`); elsewhere the cycle simply has no peers.
CREATE FUNCTION cycle_hold_peer_lists() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER
    SET search_path = pg_catalog, public, pg_temp AS $$
DECLARE
    who text;
BEGIN
    FOR who IN
        SELECT lower(s.reviewee) FROM participant s
         WHERE s.cycle_id = NEW.id AND s.role = 'self'
           AND (EXISTS (SELECT 1 FROM participant p WHERE p.cycle_id = NEW.id AND p.role = 'peer' AND NOT p.approved
                                                      AND lower(p.reviewee) = lower(s.reviewee))
                OR (NEW.peers_open AND NEW.reviewer_mode <> 'admin' AND NOT EXISTS (
                        SELECT 1 FROM participant p WHERE p.cycle_id = NEW.id AND p.role = 'peer'
                                                      AND lower(p.reviewee) = lower(s.reviewee))))
         GROUP BY lower(s.reviewee)
    LOOP
        UPDATE participant SET approved = false
         WHERE cycle_id = NEW.id AND role = 'peer' AND approved AND lower(reviewee) = who;
        INSERT INTO peer_list (cycle_id, reviewee, held) VALUES (NEW.id, who, true)
        ON CONFLICT (cycle_id, reviewee) DO UPDATE
           SET held = true, approved_by = NULL, approved_role = NULL, approved_at = NULL;
    END LOOP;
    RETURN NEW;
END $$;
REVOKE ALL ON FUNCTION cycle_hold_peer_lists() FROM PUBLIC;
CREATE TRIGGER cycle_hold_peer_lists BEFORE UPDATE OF status ON cycle
    FOR EACH ROW WHEN (OLD.status = 'draft' AND NEW.status = 'launched' AND NEW.kind = '360')
    EXECUTE FUNCTION cycle_hold_peer_lists();

-- 4. The 0087 definition plus: a proposal (never an approved row) for a held list, and the one approval of that list.
CREATE OR REPLACE FUNCTION participant_list_frozen() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER
    SET search_path = pg_catalog, public, pg_temp AS $$
DECLARE
    from_cycle uuid := NEW.cycle_id;
    st text;
BEGIN
    IF TG_OP = 'INSERT' AND (NEW.approved OR NEW.role = 'self') AND EXISTS (
            SELECT 1 FROM participant_late_ticket t WHERE t.txid = pg_current_xact_id()
               AND (t.cycle_id, t.reviewee, t.reviewer, t.role) = (NEW.cycle_id, NEW.reviewee, NEW.reviewer, NEW.role)) THEN
        RETURN NEW;
    END IF;
    IF TG_OP = 'UPDATE' THEN
        IF (NEW.cycle_id, NEW.reviewee, NEW.reviewer, NEW.role, NEW.approved)
           IS NOT DISTINCT FROM (OLD.cycle_id, OLD.reviewee, OLD.reviewer, OLD.role, OLD.approved) THEN
            RETURN NEW;
        END IF;
        IF NEW.role = 'peer' AND NEW.approved AND NOT OLD.approved
           AND (NEW.cycle_id, NEW.reviewee, NEW.reviewer, NEW.role) = (OLD.cycle_id, OLD.reviewee, OLD.reviewer, OLD.role)
           AND EXISTS (SELECT 1 FROM participant_late_ticket t WHERE t.txid = pg_current_xact_id()
                         AND (t.cycle_id, t.reviewee, t.reviewer, t.role) = (NEW.cycle_id, NEW.reviewee, NEW.reviewer, NEW.role)) THEN
            RETURN NEW;
        END IF;
        from_cycle := OLD.cycle_id;
    END IF;
    FOR st IN SELECT c.status FROM cycle c WHERE c.id IN (from_cycle, NEW.cycle_id) ORDER BY c.id FOR SHARE LOOP
        IF st <> 'draft' AND NOT (st = 'launched' AND TG_OP = 'INSERT' AND NEW.role = 'peer' AND NOT NEW.approved
                AND EXISTS (SELECT 1 FROM peer_list l WHERE l.cycle_id = NEW.cycle_id
                                                        AND l.reviewee = lower(NEW.reviewee) AND l.held)) THEN
            RAISE EXCEPTION 'the list of reviewers is fixed at launch';
        END IF;
    END LOOP;
    RETURN NEW;
END $$;

-- 5. «Додати людей» (0087) puts one approved reviewer in at once: into a held list that would be the one early peer.
CREATE FUNCTION participant_no_early_peer() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER
    SET search_path = pg_catalog, public, pg_temp AS $$
BEGIN
    IF EXISTS (SELECT 1 FROM peer_list l WHERE l.cycle_id = NEW.cycle_id AND l.reviewee = lower(NEW.reviewee) AND l.held) THEN
        RAISE EXCEPTION 'the list of peers of this person is not approved yet' USING ERRCODE = 'SV401', DETAIL = 'held';
    END IF;
    RETURN NEW;
END $$;
REVOKE ALL ON FUNCTION participant_no_early_peer() FROM PUBLIC;
CREATE TRIGGER participant_no_early_peer BEFORE INSERT ON participant
    FOR EACH ROW WHEN (NEW.role = 'peer' AND NEW.approved) EXECUTE FUNCTION participant_no_early_peer();

-- Must somebody else approve this person's own list of peers? (`p_mode` = the cycle's reviewer_mode.)
CREATE FUNCTION own_peers_need_another(p_mode text, p_person text) RETURNS boolean
    LANGUAGE sql STABLE SET search_path = pg_catalog, public, pg_temp AS $$
    SELECT p_mode = 'approver'
        OR EXISTS (SELECT 1 FROM directory d JOIN directory m ON lower(m.work_email) = lower(d.manager_email)
                    WHERE lower(d.work_email) = lower(p_person) AND lower(m.work_email) <> lower(d.work_email))
$$;
REVOKE ALL ON FUNCTION own_peers_need_another(text, text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION own_peers_need_another(text, text) TO surveys_web;

-- 6. The whole list of one person is approved, in a draft or once after the launch. The rights are checked here as well:
--    the person's manager in the directory, the named approver of the cycle, or an admin; nobody but an admin while the
--    choice is not open; nobody decides on their own list, except an admin who has no manager. `p_seen` = the peers the page showed: an
--    approval cannot be taken back, so a list that changed meanwhile is refused.
--    Returns ok | status | deadline | fixed | denied | empty | changed | people | conflict. Nothing is written unless ok.
CREATE FUNCTION approve_peer_list(p_cycle uuid, p_reviewee text, p_actor text, p_seen text[]) RETURNS text
    LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp AS $$
DECLARE
    c cycle%ROWTYPE;
    who text := lower(trim(p_reviewee));
    me text := lower(trim(p_actor));
    is_admin boolean;
    as_role text;
    names text[];
BEGIN
    SELECT * INTO c FROM cycle WHERE id = p_cycle FOR UPDATE;
    IF NOT FOUND OR c.kind <> '360' OR c.status NOT IN ('draft', 'launched')
       OR EXISTS (SELECT 1 FROM cycle_cancel_request q WHERE q.cycle_id = p_cycle)
       OR NOT EXISTS (SELECT 1 FROM participant s WHERE s.cycle_id = p_cycle AND s.role = 'self' AND lower(s.reviewee) = who) THEN
        RETURN 'status';
    END IF;
    is_admin := EXISTS (SELECT 1 FROM directory_grant g JOIN directory d ON d.person_key = g.person_key
                         WHERE lower(d.work_email) = me AND g.scope = 'surveys_admin');
    IF c.reviewer_mode = 'approver' THEN
        as_role := CASE WHEN lower(c.peer_approver) = me THEN CASE WHEN who <> me THEN 'approver' END
                        WHEN is_admin THEN 'hr' END;
    ELSIF c.reviewer_mode = 'admin' THEN
        as_role := CASE WHEN is_admin THEN 'hr' END;
    ELSE
        as_role := CASE WHEN EXISTS (SELECT 1 FROM directory d WHERE lower(d.work_email) = who AND lower(d.manager_email) = me
                                                                 AND who <> me) THEN 'manager'
                        WHEN is_admin THEN 'hr' END;
    END IF;
    IF as_role IS NULL OR (NOT is_admin AND NOT c.peers_open)
       OR (who = me AND own_peers_need_another(c.reviewer_mode, me)) THEN
        RETURN 'denied';
    END IF;
    IF c.status = 'launched' THEN
        IF NOT EXISTS (SELECT 1 FROM peer_list l WHERE l.cycle_id = p_cycle AND l.reviewee = who AND l.held) THEN
            RETURN 'fixed';
        END IF;
        IF c.closes_at IS NOT NULL AND c.closes_at <= clock_timestamp() THEN
            RETURN 'deadline';
        END IF;
    END IF;
    SELECT array_agg(DISTINCT lower(p.reviewer) ORDER BY lower(p.reviewer)) INTO names FROM participant p
     WHERE p.cycle_id = p_cycle AND p.role = 'peer' AND lower(p.reviewee) = who;
    IF names IS NULL THEN
        RETURN 'empty';
    END IF;
    IF names IS DISTINCT FROM (SELECT array_agg(DISTINCT lower(x) ORDER BY lower(x)) FROM unnest(p_seen) x) THEN
        RETURN 'changed';
    END IF;
    IF EXISTS (SELECT 1 FROM unnest(names) x WHERE NOT EXISTS (SELECT 1 FROM directory d WHERE lower(d.work_email) = x)
                  AND NOT EXISTS (SELECT 1 FROM external_reviewer e WHERE e.cycle_id = p_cycle AND e.email = x
                                                                       AND e.revoked_at IS NULL)) THEN
        RETURN 'people';
    END IF;
    IF EXISTS (SELECT 1 FROM unnest(names) x WHERE peer_conflict(p_cycle, who, x)) THEN
        RETURN 'conflict';
    END IF;

    IF c.status = 'launched' THEN
        INSERT INTO participant_late_ticket (txid, cycle_id, reviewee, reviewer, role)
        SELECT pg_current_xact_id(), p.cycle_id, p.reviewee, p.reviewer, p.role FROM participant p
         WHERE p.cycle_id = p_cycle AND p.role = 'peer' AND lower(p.reviewee) = who;
    END IF;
    UPDATE participant SET approved = true
     WHERE cycle_id = p_cycle AND role = 'peer' AND lower(reviewee) = who AND NOT approved;
    IF c.status = 'launched' THEN
        DELETE FROM participant_late_ticket WHERE txid = pg_current_xact_id() AND cycle_id = p_cycle;
        INSERT INTO notify_added (cycle_id, recipient)  -- an outside reviewer has an own invitation (0069)
        SELECT p_cycle, x FROM unnest(names) x
         WHERE NOT EXISTS (SELECT 1 FROM external_reviewer e WHERE e.cycle_id = p_cycle AND e.email = x);
    END IF;
    INSERT INTO peer_list AS l (cycle_id, reviewee, entered_by, entered_role, entered_at,
                                approved_by, approved_role, approved_at)
    VALUES (p_cycle, who, me, as_role, now(), me, as_role, now())
    ON CONFLICT (cycle_id, reviewee) DO UPDATE
       SET entered_by = coalesce(l.entered_by, me),
           entered_role = CASE WHEN l.entered_by IS NULL THEN as_role ELSE l.entered_role END,
           entered_at = coalesce(l.entered_at, now()),
           approved_by = me, approved_role = as_role, approved_at = now(), held = false;
    INSERT INTO cycle_audit (cycle_id, action, actor, detail)
    VALUES (p_cycle, 'participants', me, left('peer list approved (' || as_role || '): ' || who, 200));
    RETURN 'ok';
END $$;
REVOKE ALL ON FUNCTION approve_peer_list(uuid, text, text, text[]) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION approve_peer_list(uuid, text, text, text[]) TO surveys_web;

-- A list approved row by row in a draft: who decided last. The web role cannot write these columns itself.
CREATE FUNCTION note_peer_approval(p_cycle uuid, p_reviewee text, p_actor text, p_role text) RETURNS void
    LANGUAGE sql SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp AS $$
    INSERT INTO peer_list (cycle_id, reviewee, approved_by, approved_role, approved_at)
    SELECT c.id, lower(p_reviewee), lower(p_actor), p_role, now() FROM cycle c WHERE c.id = p_cycle AND c.status = 'draft'
    ON CONFLICT (cycle_id, reviewee) DO UPDATE
       SET approved_by = excluded.approved_by, approved_role = excluded.approved_role, approved_at = excluded.approved_at
$$;
REVOKE ALL ON FUNCTION note_peer_approval(uuid, text, text, text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION note_peer_approval(uuid, text, text, text) TO surveys_web;

-- 7. The 0110 definition with a technical maximum in place of the six: a list this long is a mistake, not a choice. The
--    number is the web app's MAX_PEERS.
CREATE OR REPLACE FUNCTION participant_peer_limit() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER
    SET search_path = pg_catalog, public, pg_temp AS $$
BEGIN
    IF NEW.role = 'peer' THEN
        PERFORM pg_advisory_xact_lock(hashtextextended('peers ' || NEW.cycle_id || ' ' || lower(NEW.reviewee), 0));
        IF (SELECT count(*) FROM participant p WHERE p.cycle_id = NEW.cycle_id AND p.role = 'peer'
                AND lower(p.reviewee) = lower(NEW.reviewee) AND lower(p.reviewer) <> lower(NEW.reviewer)) >= 50 THEN
            RETURN NULL;
        END IF;
    END IF;
    RETURN NEW;
END $$;
