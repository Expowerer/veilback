-- Migration 0195 (all forms about one person go out together). No BEGIN/COMMIT (the applier wraps the file).
--
-- In a cycle with `owner_rules` and `forms_together` no form about a person is sent, shown or gets a permit before that
-- person's list of colleagues is approved: the self review, the manager's, the second manager's and the direct reports'
-- wait with the peers. The launch notes them in `held_form` and leaves their rows not approved; the one approval of the
-- list switches on exactly those rows. A cycle without the two flags keeps the 0150 behaviour (only peers wait).

CREATE TABLE held_form (
    cycle_id uuid NOT NULL REFERENCES cycle (id) ON DELETE CASCADE,
    reviewee text NOT NULL CHECK (reviewee = lower(reviewee)),
    reviewer text NOT NULL,
    role     text NOT NULL,
    PRIMARY KEY (cycle_id, reviewee, reviewer, role)
);
GRANT SELECT ON held_form TO surveys_web;
GRANT SELECT (cycle_id), DELETE ON held_form TO surveys_retention;

-- The manager of a person as this cycle names them: in a draft and in a cycle with the new rules the cycle's own manager
-- row (HR may have replaced the directory's), else the directory's manager. A cycle launched before keeps the directory.
CREATE FUNCTION cycle_manager_of(p_cycle uuid, p_person text) RETURNS text LANGUAGE sql STABLE SECURITY DEFINER
    SET search_path = pg_catalog, public, pg_temp AS $$
    SELECT coalesce(
        (SELECT lower(m.reviewer) FROM participant m JOIN cycle c ON c.id = m.cycle_id
          WHERE m.cycle_id = p_cycle AND m.role = 'manager' AND lower(m.reviewee) = lower(p_person)
            AND (c.status = 'draft' OR c.owner_rules) LIMIT 1),
        (SELECT lower(d.manager_email) FROM directory d WHERE lower(d.work_email) = lower(p_person)))
$$;
REVOKE ALL ON FUNCTION cycle_manager_of(uuid, text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION cycle_manager_of(uuid, text) TO surveys_web;

-- The 0150 definition. New rules (`NEW.owner_rules` is already set, trigger cycle_a_owner_rules fires first):
--   * people can still choose after the launch: the choice is opened with it unless the administrator assigns the peers;
--   * `forms_together`: a list is held unless it was approved in the draft (no undecided proposal, and either an approved
--     peer or a recorded approval, which may be of an empty list), and every other form about the person is held with it.
CREATE OR REPLACE FUNCTION cycle_hold_peer_lists() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER
    SET search_path = pg_catalog, public, pg_temp AS $$
DECLARE
    who text;
    together boolean := NEW.owner_rules AND NEW.forms_together;
BEGIN
    IF NEW.owner_rules AND NEW.reviewer_mode <> 'admin' THEN
        NEW.peers_open := true;
    END IF;
    FOR who IN
        SELECT lower(s.reviewee) FROM participant s
         WHERE s.cycle_id = NEW.id AND s.role = 'self'
           AND NOT (NEW.owner_rules AND form_type_off(NEW.id, 'peer'))  -- no colleagues here: nothing to wait for
           AND (EXISTS (SELECT 1 FROM participant p WHERE p.cycle_id = NEW.id AND p.role = 'peer' AND NOT p.approved
                                                      AND lower(p.reviewee) = lower(s.reviewee))
                OR (NOT EXISTS (SELECT 1 FROM participant p WHERE p.cycle_id = NEW.id AND p.role = 'peer'
                                                      AND lower(p.reviewee) = lower(s.reviewee))
                    AND CASE WHEN together
                             THEN NOT EXISTS (SELECT 1 FROM peer_list l WHERE l.cycle_id = NEW.id
                                                 AND l.reviewee = lower(s.reviewee) AND l.approved_by IS NOT NULL)
                             ELSE NEW.peers_open AND NEW.reviewer_mode <> 'admin' END))
         GROUP BY lower(s.reviewee)
    LOOP
        UPDATE participant SET approved = false
         WHERE cycle_id = NEW.id AND role = 'peer' AND approved AND lower(reviewee) = who;
        INSERT INTO peer_list (cycle_id, reviewee, held) VALUES (NEW.id, who, true)
        ON CONFLICT (cycle_id, reviewee) DO UPDATE
           SET held = true, approved_by = NULL, approved_role = NULL, approved_at = NULL;
        IF together THEN
            INSERT INTO held_form (cycle_id, reviewee, reviewer, role)
            SELECT p.cycle_id, who, p.reviewer, p.role FROM participant p
             WHERE p.cycle_id = NEW.id AND lower(p.reviewee) = who AND p.role <> 'peer' AND p.approved;
            UPDATE participant SET approved = false
             WHERE cycle_id = NEW.id AND lower(reviewee) = who AND role <> 'peer' AND approved;
        END IF;
    END LOOP;
    RETURN NEW;
END $$;

-- The 0150 definition; the approval of a held list may now switch on a row of any role (only the definer functions can
-- write a ticket).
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
        IF NEW.approved AND NOT OLD.approved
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

-- No single form is added into a held list from outside (the 0150 rule, now for every role where forms go together).
CREATE OR REPLACE FUNCTION participant_no_early_peer() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER
    SET search_path = pg_catalog, public, pg_temp AS $$
BEGIN
    IF EXISTS (SELECT 1 FROM peer_list l JOIN cycle c ON c.id = l.cycle_id
                WHERE l.cycle_id = NEW.cycle_id AND l.reviewee = lower(NEW.reviewee) AND l.held
                  AND (NEW.role = 'peer' OR (c.owner_rules AND c.forms_together))) THEN
        RAISE EXCEPTION 'the list of peers of this person is not approved yet' USING ERRCODE = 'SV401', DETAIL = 'held';
    END IF;
    RETURN NEW;
END $$;
DROP TRIGGER participant_no_early_peer ON participant;
CREATE TRIGGER participant_no_early_peer BEFORE INSERT ON participant
    FOR EACH ROW WHEN (NEW.approved) EXECUTE FUNCTION participant_no_early_peer();

-- The 0150 definition with, for a draft and for a cycle with the new rules:
--   * the HR right approves too (one person's list, never their own);
--   * the manager is the cycle's manager (`cycle_manager_of`);
--   * with `forms_together` an empty list can be approved, and the approval gives out every held form about the person.
CREATE OR REPLACE FUNCTION approve_peer_list(p_cycle uuid, p_reviewee text, p_actor text, p_seen text[]) RETURNS text
    LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp AS $$
DECLARE
    c cycle%ROWTYPE;
    who text := lower(trim(p_reviewee));
    me text := lower(trim(p_actor));
    is_admin boolean;
    is_hr boolean;
    new_rules boolean;
    as_role text;
    names text[];
BEGIN
    SELECT * INTO c FROM cycle WHERE id = p_cycle FOR UPDATE;
    IF NOT FOUND OR c.kind <> '360' OR c.status NOT IN ('draft', 'launched')
       OR EXISTS (SELECT 1 FROM cycle_cancel_request q WHERE q.cycle_id = p_cycle)
       OR NOT EXISTS (SELECT 1 FROM participant s WHERE s.cycle_id = p_cycle AND s.role = 'self' AND lower(s.reviewee) = who) THEN
        RETURN 'status';
    END IF;
    new_rules := c.status = 'draft' OR c.owner_rules;
    is_admin := EXISTS (SELECT 1 FROM directory_grant g JOIN directory d ON d.person_key = g.person_key
                         WHERE lower(d.work_email) = me AND g.scope = 'surveys_admin');
    is_hr := new_rules AND EXISTS (SELECT 1 FROM directory_grant g JOIN directory d ON d.person_key = g.person_key
                                    WHERE lower(d.work_email) = me AND g.scope = 'surveys_hr');
    IF c.reviewer_mode = 'approver' THEN
        as_role := CASE WHEN lower(c.peer_approver) = me AND who <> me THEN 'approver'
                        WHEN is_admin OR is_hr THEN 'hr' END;
    ELSIF c.reviewer_mode = 'admin' THEN
        as_role := CASE WHEN is_admin OR is_hr THEN 'hr' END;
    ELSE
        as_role := CASE WHEN who <> me AND cycle_manager_of(p_cycle, who) = me THEN 'manager'
                        WHEN is_admin OR is_hr THEN 'hr' END;
    END IF;
    -- own list: only the administrator nobody stands above (0150); never by the HR right
    IF as_role IS NULL OR (NOT is_admin AND NOT is_hr AND NOT c.peers_open)
       OR (who = me AND (NOT is_admin OR own_peers_need_another(c.reviewer_mode, me))) THEN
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
    SELECT coalesce(array_agg(DISTINCT lower(p.reviewer) ORDER BY lower(p.reviewer)), '{}') INTO names FROM participant p
     WHERE p.cycle_id = p_cycle AND p.role = 'peer' AND lower(p.reviewee) = who;
    IF names = '{}' AND NOT (new_rules AND c.forms_together) THEN
        RETURN 'empty';
    END IF;
    IF names IS DISTINCT FROM (SELECT coalesce(array_agg(DISTINCT lower(x) ORDER BY lower(x)), '{}')
                                 FROM unnest(p_seen) x) THEN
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
         WHERE p.cycle_id = p_cycle AND lower(p.reviewee) = who
           AND (p.role = 'peer' OR EXISTS (SELECT 1 FROM held_form h WHERE h.cycle_id = p.cycle_id AND h.reviewee = who
                                              AND h.reviewer = p.reviewer AND h.role = p.role));
        -- every form about the person goes out in this one step; the invitations to those who now have one
        INSERT INTO notify_added (cycle_id, recipient)  -- an outside reviewer has an own invitation (0069)
        SELECT p_cycle, lower(t.reviewer) FROM participant_late_ticket t
         WHERE t.txid = pg_current_xact_id() AND t.cycle_id = p_cycle AND t.reviewee = who
           AND NOT EXISTS (SELECT 1 FROM external_reviewer e WHERE e.cycle_id = p_cycle AND e.email = lower(t.reviewer))
         GROUP BY lower(t.reviewer);
    END IF;
    UPDATE participant p SET approved = true
     WHERE p.cycle_id = p_cycle AND lower(p.reviewee) = who AND NOT p.approved
       AND (p.role = 'peer' OR (c.status = 'launched' AND EXISTS (SELECT 1 FROM held_form h WHERE h.cycle_id = p.cycle_id
                                   AND h.reviewee = who AND h.reviewer = p.reviewer AND h.role = p.role)));
    IF c.status = 'launched' THEN
        DELETE FROM participant_late_ticket WHERE txid = pg_current_xact_id() AND cycle_id = p_cycle;
        DELETE FROM held_form WHERE cycle_id = p_cycle AND reviewee = who;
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

-- «Додати людей» (0087) reads from the self rows whether the cycle was made without self forms: a held self row is not one
-- that was switched off. And a real launch (0059) has a form to give out later when every list is still held.
DO $$
DECLARE
    pair record;
    def text;
    newdef text;
BEGIN
    FOR pair IN SELECT * FROM (VALUES
        ('add_reviewers_after_launch', 'bool_or(p.approved)',
         'bool_or(p.approved OR EXISTS (SELECT 1 FROM held_form h WHERE h.cycle_id = p.cycle_id '
         || 'AND h.reviewee = lower(p.reviewee) AND h.role = ''self''))'),
        ('real_run_launch_check', 'p.cycle_id = c.id AND p.approved)',
         'p.cycle_id = c.id AND p.approved) AND NOT EXISTS (SELECT 1 FROM held_form h WHERE h.cycle_id = c.id) '
         || 'AND NOT (c.owner_rules AND c.forms_together AND EXISTS (SELECT 1 FROM participant q '
         || 'WHERE q.cycle_id = c.id AND q.role = ''peer''))')) AS t(fn, old, new)
    LOOP
        SELECT pg_get_functiondef(p.oid) INTO def FROM pg_proc p
         WHERE p.proname = pair.fn AND p.pronamespace = 'public'::regnamespace;
        newdef := replace(def, pair.old, pair.new);
        IF def IS NULL OR newdef = def THEN
            RAISE EXCEPTION '% has an unexpected shape', pair.fn;
        END IF;
        EXECUTE newdef;
    END LOOP;
END $$;

-- A form type with no question for its role is switched off (PRT-4): in a cycle with the new rules nobody gets such a
-- form, and none is added later. The rows stay (the manager row also names a recipient of the report).
CREATE FUNCTION form_type_off(p_cycle uuid, p_role text) RETURNS boolean LANGUAGE sql STABLE SECURITY DEFINER
    SET search_path = pg_catalog, public, pg_temp AS $$
    SELECT EXISTS (SELECT 1 FROM cycle_question q WHERE q.cycle_id = p_cycle)
       AND NOT EXISTS (SELECT 1 FROM cycle_question q WHERE q.cycle_id = p_cycle
                          AND CASE WHEN p_role = 'manager2' THEN 'manager' ELSE p_role END = ANY (q.roles))
$$;
REVOKE ALL ON FUNCTION form_type_off(uuid, text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION form_type_off(uuid, text) TO surveys_web;

-- Sorts before cycle_hold_peer_lists, so a form that is switched off is never held for a later approval.
CREATE FUNCTION cycle_form_types_off() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER
    SET search_path = pg_catalog, public, pg_temp AS $$
BEGIN
    IF NEW.owner_rules THEN
        IF form_type_off(NEW.id, 'peer') THEN
            DELETE FROM participant WHERE cycle_id = NEW.id AND role = 'peer';
        END IF;
        UPDATE participant SET approved = false
         WHERE cycle_id = NEW.id AND role <> 'peer' AND approved AND form_type_off(NEW.id, role);
    END IF;
    RETURN NEW;
END $$;
REVOKE ALL ON FUNCTION cycle_form_types_off() FROM PUBLIC;
CREATE TRIGGER cycle_form_types_off BEFORE UPDATE OF status ON cycle
    FOR EACH ROW WHEN (OLD.status = 'draft' AND NEW.status = 'launched' AND NEW.kind = '360')
    EXECUTE FUNCTION cycle_form_types_off();

CREATE FUNCTION participant_form_type_off() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER
    SET search_path = pg_catalog, public, pg_temp AS $$
BEGIN
    IF NEW.role <> 'self' AND EXISTS (SELECT 1 FROM cycle c WHERE c.id = NEW.cycle_id AND c.status = 'launched'
                                         AND c.owner_rules) AND form_type_off(NEW.cycle_id, NEW.role) THEN
        RAISE EXCEPTION 'this type of form is switched off in the cycle' USING ERRCODE = 'SV401', DETAIL = 'shape';
    END IF;
    RETURN NEW;
END $$;
REVOKE ALL ON FUNCTION participant_form_type_off() FROM PUBLIC;
CREATE TRIGGER participant_form_type_off BEFORE INSERT ON participant
    FOR EACH ROW WHEN (NEW.approved) EXECUTE FUNCTION participant_form_type_off();
