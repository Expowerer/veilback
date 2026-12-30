-- Migration 0328 (switch `form_changes`, PRT-20 / PRT-21: take a colleague off a launched list, cancel a wrong form).
-- No BEGIN/COMMIT (the applier wraps the file).
--
-- One person asks with a reason, another one confirms: the reviewee's manager, HR of the cycle's list, or the additional
-- approver of the cycle; the reviewee does neither, and nobody decides while acting as somebody.
-- THE RULE OF THIS FILE: nothing here reads whether the form was sent, begun or declined. The answer to the person who
-- cancels, the journal, the lists and the timing are therefore the same for every state of the form. The participant row
-- stays as it was, so the counts of participation, the range and the thresholds do not move when a form is cancelled. A
-- sent answer stays counted; a form not yet sent gets no new permit and no reminder.
-- A confirmed cancel can be taken back until the deadline, again by two people. The form then works as before; the group
-- stays «touched» for good (`restored_form`), so its anonymity rule never gets weaker than after the cancel.
UPDATE rule_switch SET built = true WHERE code = 'form_changes';

CREATE TABLE cancelled_form (
    cycle_id     uuid NOT NULL,
    reviewee     text NOT NULL,
    reviewer     text NOT NULL,
    role         text NOT NULL CHECK (role IN ('peer', 'report')),
    reason       text NOT NULL CHECK (reason IN ('not_worked', 'wrong_person', 'wrong_role', 'other')),
    note         text NOT NULL DEFAULT '' CHECK (length(note) <= 200),
    requested_by text NOT NULL,
    requested_at timestamptz NOT NULL DEFAULT now(),
    confirmed_by text,  -- NULL = only asked for, the form works as before
    confirmed_at timestamptz,
    back_note         text CHECK (length(back_note) <= 200),  -- a request to take a confirmed cancel back
    back_requested_by text,
    back_requested_at timestamptz,
    CHECK ((back_requested_by IS NULL) = (back_requested_at IS NULL)),
    CHECK (back_requested_by IS NULL OR confirmed_at IS NOT NULL),
    PRIMARY KEY (cycle_id, reviewee, reviewer, role),
    FOREIGN KEY (cycle_id, reviewee, reviewer, role) REFERENCES participant (cycle_id, reviewee, reviewer, role)
        ON UPDATE CASCADE ON DELETE CASCADE,
    CHECK ((confirmed_by IS NULL) = (confirmed_at IS NULL)),
    CHECK (confirmed_by IS DISTINCT FROM requested_by)
);
GRANT SELECT ON cancelled_form TO surveys_web;  -- writes go through the functions below
GRANT SELECT (cycle_id), DELETE ON cancelled_form TO surveys_retention;

-- A cancel that was taken back: the group keeps the ordinary threshold. Read only through the functions below.
CREATE TABLE restored_form (
    cycle_id    uuid NOT NULL,
    reviewee    text NOT NULL,
    reviewer    text NOT NULL,
    role        text NOT NULL CHECK (role IN ('peer', 'report')),
    restored_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (cycle_id, reviewee, reviewer, role),
    FOREIGN KEY (cycle_id, reviewee, reviewer, role) REFERENCES participant (cycle_id, reviewee, reviewer, role)
        ON UPDATE CASCADE ON DELETE CASCADE
);
GRANT SELECT (cycle_id), DELETE ON restored_form TO surveys_retention;

CREATE FUNCTION form_cancelled(p_cycle uuid, p_reviewee text, p_reviewer text, p_role text) RETURNS boolean
    LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp AS $$
    SELECT EXISTS (SELECT 1 FROM cancelled_form f WHERE f.confirmed_at IS NOT NULL AND f.cycle_id = p_cycle
                      AND lower(f.reviewee) = lower(p_reviewee) AND lower(f.reviewer) = lower(p_reviewer) AND f.role = p_role)
$$;
REVOKE ALL ON FUNCTION form_cancelled(uuid, text, text, text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION form_cancelled(uuid, text, text, text) TO surveys_web, surveys_notify;

-- 'confirm' = may ask and confirm somebody else's request (the reviewee's manager; HR on the HR list of a cycle with the
-- current rules; the additional approver of the cycle, or a lone HR person could confirm nothing for a person without a
-- manager); 'ask' = may only ask (the named approver of the lists); NULL = nothing. Never on one's own report, only with
-- the switch of the cycle.
CREATE FUNCTION form_change_right(p_cycle uuid, p_reviewee text, p_actor text) RETURNS text
    LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp AS $$
    SELECT CASE
        WHEN lower(trim(p_reviewee)) = lower(trim(p_actor))
          OR NOT EXISTS (SELECT 1 FROM cycle c WHERE c.id = p_cycle AND c.kind = '360' AND c.status = 'launched')
          OR NOT rule_on(p_cycle, 'form_changes') THEN NULL
        WHEN cycle_manager_of(p_cycle, lower(trim(p_reviewee))) = lower(trim(p_actor)) THEN 'confirm'
        WHEN EXISTS (SELECT 1 FROM cycle c
                       JOIN cycle_hr_viewer v ON v.cycle_id = c.id
                       JOIN directory d ON d.person_key = v.person_key
                       JOIN directory_grant g ON g.person_key = v.person_key AND g.scope = 'surveys_hr'
                      WHERE c.id = p_cycle AND c.owner_rules AND lower(d.work_email) = lower(trim(p_actor))) THEN 'confirm'
        WHEN EXISTS (SELECT 1 FROM cycle c JOIN directory d ON lower(d.work_email) = c.late_approver
                      WHERE c.id = p_cycle AND c.late_approver = lower(trim(p_actor))) THEN 'confirm'
        WHEN late_peer_right(p_cycle, p_reviewee, p_actor) = 'approver' THEN 'ask'
    END
$$;
REVOKE ALL ON FUNCTION form_change_right(uuid, text, text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION form_change_right(uuid, text, text) TO surveys_web;

-- Why no form of this cycle can be cancelled now: NULL = it can. Holds the cycle against a close meanwhile.
CREATE FUNCTION form_change_closed(p_cycle uuid) RETURNS text
    LANGUAGE plpgsql SET search_path = pg_catalog, public, pg_temp AS $$
DECLARE
    c cycle%ROWTYPE;
BEGIN
    SELECT * INTO c FROM cycle WHERE id = p_cycle FOR SHARE;
    IF NOT FOUND OR c.status <> 'launched' OR EXISTS (SELECT 1 FROM cycle_cancel_request q WHERE q.cycle_id = p_cycle) THEN
        RETURN 'status';
    END IF;
    IF c.closes_at <= clock_timestamp() THEN
        RETURN 'deadline';
    END IF;
    RETURN NULL;
END $$;
REVOKE ALL ON FUNCTION form_change_closed(uuid) FROM PUBLIC;

-- Codes: ok, denied, status, deadline, reason, twice (already asked for or cancelled).
CREATE FUNCTION ask_form_cancel(p_cycle uuid, p_reviewee text, p_reviewer text, p_actor text, p_reason text, p_note text,
                                p_role text)
    RETURNS text LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp AS $$
DECLARE
    me text := lower(trim(p_actor));
    p participant%ROWTYPE;
    code text;
BEGIN
    IF form_change_right(p_cycle, p_reviewee, me) IS NULL THEN
        RETURN 'denied';
    END IF;
    code := form_change_closed(p_cycle);
    IF code IS NOT NULL THEN
        RETURN code;
    END IF;
    IF p_reason IS NULL OR p_reason NOT IN ('not_worked', 'wrong_person', 'wrong_role', 'other')
       OR length(coalesce(trim(p_note), '')) > 200 THEN
        RETURN 'reason';
    END IF;
    -- colleagues and direct reports; an outside reviewer has a revoke of their own
    SELECT x.* INTO p FROM participant x
     WHERE x.cycle_id = p_cycle AND lower(x.reviewee) = lower(trim(p_reviewee)) AND lower(x.reviewer) = lower(trim(p_reviewer))
       AND x.approved AND x.role = p_role AND x.role IN ('peer', 'report')
       AND NOT EXISTS (SELECT 1 FROM external_reviewer e WHERE e.cycle_id = p_cycle AND e.email = lower(x.reviewer));
    IF NOT FOUND THEN
        RETURN 'status';
    END IF;
    INSERT INTO cancelled_form (cycle_id, reviewee, reviewer, role, reason, note, requested_by)
    VALUES (p_cycle, p.reviewee, p.reviewer, p.role, p_reason, coalesce(trim(p_note), ''), me)
    ON CONFLICT DO NOTHING;
    IF NOT FOUND THEN
        RETURN 'twice';
    END IF;
    INSERT INTO cycle_audit (cycle_id, action, actor, detail)
    VALUES (p_cycle, 'form_change', me,
            left('asked to cancel a form (' || p_reason || '): ' || lower(p.reviewer) || ' → ' || lower(p.reviewee), 200));
    RETURN 'ok';
END $$;
REVOKE ALL ON FUNCTION ask_form_cancel(uuid, text, text, text, text, text, text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION ask_form_cancel(uuid, text, text, text, text, text, text) TO surveys_web;

-- p_yes: confirm (whoever has 'confirm', never who asked), else decline or take back a request not yet confirmed.
-- Codes: ok, denied, status, deadline, own (asked by the same person), changed.
CREATE FUNCTION decide_form_cancel(p_cycle uuid, p_reviewee text, p_reviewer text, p_actor text, p_yes boolean,
                                   p_role text)
    RETURNS text LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp AS $$
DECLARE
    me text := lower(trim(p_actor));
    as_role text := form_change_right(p_cycle, p_reviewee, p_actor);
    f cancelled_form%ROWTYPE;
    code text;
BEGIN
    -- two people decide: an administrator acting as one of them would be both
    IF as_role IS NULL OR coalesce(current_setting('surveys.act_as', true), '') <> '' THEN
        RETURN 'denied';
    END IF;
    code := form_change_closed(p_cycle);
    IF code IS NOT NULL THEN
        RETURN code;
    END IF;
    SELECT x.* INTO f FROM cancelled_form x
     WHERE x.cycle_id = p_cycle AND lower(x.reviewee) = lower(trim(p_reviewee)) AND lower(x.reviewer) = lower(trim(p_reviewer))
       AND x.role = p_role AND x.confirmed_at IS NULL FOR UPDATE;
    IF NOT FOUND THEN
        RETURN 'changed';
    END IF;
    IF p_yes THEN
        IF as_role <> 'confirm' THEN
            RETURN 'denied';
        END IF;
        IF f.requested_by = me THEN
            RETURN 'own';
        END IF;
        UPDATE cancelled_form SET confirmed_by = me, confirmed_at = now()
         WHERE (cycle_id, reviewee, reviewer, role) = (f.cycle_id, f.reviewee, f.reviewer, f.role);
    ELSE
        IF as_role <> 'confirm' AND f.requested_by <> me THEN
            RETURN 'denied';
        END IF;
        DELETE FROM cancelled_form WHERE (cycle_id, reviewee, reviewer, role) = (f.cycle_id, f.reviewee, f.reviewer, f.role);
    END IF;
    INSERT INTO cycle_audit (cycle_id, action, actor, detail)
    VALUES (p_cycle, 'form_change', me,
            left(CASE WHEN p_yes THEN 'form cancelled (' || f.reason || '): ' ELSE 'request to cancel a form declined: ' END
                 || lower(f.reviewer) || ' → ' || lower(f.reviewee), 200));
    RETURN 'ok';
END $$;
REVOKE ALL ON FUNCTION decide_form_cancel(uuid, text, text, text, boolean, text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION decide_form_cancel(uuid, text, text, text, boolean, text) TO surveys_web;

-- Taking a confirmed cancel back: the same rights and the same two people. Never while acting as somebody.
-- Codes: ok, denied, status, deadline, reason (no note, or a long one), twice (already asked for).
CREATE FUNCTION ask_form_restore(p_cycle uuid, p_reviewee text, p_reviewer text, p_actor text, p_note text, p_role text)
    RETURNS text LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp AS $$
DECLARE
    me text := lower(trim(p_actor));
    f cancelled_form%ROWTYPE;
    code text;
BEGIN
    IF form_change_right(p_cycle, p_reviewee, me) IS NULL OR coalesce(current_setting('surveys.act_as', true), '') <> '' THEN
        RETURN 'denied';
    END IF;
    code := form_change_closed(p_cycle);
    IF code IS NOT NULL THEN
        RETURN code;
    END IF;
    IF coalesce(trim(p_note), '') = '' OR length(trim(p_note)) > 200 THEN
        RETURN 'reason';
    END IF;
    SELECT x.* INTO f FROM cancelled_form x
     WHERE x.cycle_id = p_cycle AND lower(x.reviewee) = lower(trim(p_reviewee)) AND lower(x.reviewer) = lower(trim(p_reviewer))
       AND x.role = p_role AND x.confirmed_at IS NOT NULL FOR UPDATE;
    IF NOT FOUND THEN
        RETURN 'status';
    END IF;
    IF f.back_requested_by IS NOT NULL THEN
        RETURN 'twice';
    END IF;
    UPDATE cancelled_form SET back_note = trim(p_note), back_requested_by = me, back_requested_at = now()
     WHERE (cycle_id, reviewee, reviewer, role) = (f.cycle_id, f.reviewee, f.reviewer, f.role);
    INSERT INTO cycle_audit (cycle_id, action, actor, detail)
    VALUES (p_cycle, 'form_change', me,
            left('asked to reopen a form: ' || lower(f.reviewer) || ' → ' || lower(f.reviewee), 200));
    RETURN 'ok';
END $$;
REVOKE ALL ON FUNCTION ask_form_restore(uuid, text, text, text, text, text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION ask_form_restore(uuid, text, text, text, text, text) TO surveys_web;

-- Codes: ok, denied, status, deadline, own, changed.
CREATE FUNCTION decide_form_restore(p_cycle uuid, p_reviewee text, p_reviewer text, p_actor text, p_yes boolean,
                                    p_role text)
    RETURNS text LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp AS $$
DECLARE
    me text := lower(trim(p_actor));
    as_role text := form_change_right(p_cycle, p_reviewee, p_actor);
    f cancelled_form%ROWTYPE;
    code text;
BEGIN
    IF as_role IS NULL OR coalesce(current_setting('surveys.act_as', true), '') <> '' THEN
        RETURN 'denied';
    END IF;
    code := form_change_closed(p_cycle);
    IF code IS NOT NULL THEN
        RETURN code;
    END IF;
    SELECT x.* INTO f FROM cancelled_form x
     WHERE x.cycle_id = p_cycle AND lower(x.reviewee) = lower(trim(p_reviewee)) AND lower(x.reviewer) = lower(trim(p_reviewer))
       AND x.role = p_role AND x.back_requested_by IS NOT NULL FOR UPDATE;
    IF NOT FOUND THEN
        RETURN 'changed';
    END IF;
    IF p_yes THEN
        IF as_role <> 'confirm' THEN
            RETURN 'denied';
        END IF;
        IF f.back_requested_by = me THEN
            RETURN 'own';
        END IF;
        INSERT INTO restored_form (cycle_id, reviewee, reviewer, role)
        VALUES (f.cycle_id, f.reviewee, f.reviewer, f.role)
        ON CONFLICT (cycle_id, reviewee, reviewer, role) DO UPDATE SET restored_at = now();
        DELETE FROM cancelled_form WHERE (cycle_id, reviewee, reviewer, role) = (f.cycle_id, f.reviewee, f.reviewer, f.role);
    ELSE
        IF as_role <> 'confirm' AND f.back_requested_by <> me THEN
            RETURN 'denied';
        END IF;
        UPDATE cancelled_form SET back_note = NULL, back_requested_by = NULL, back_requested_at = NULL
         WHERE (cycle_id, reviewee, reviewer, role) = (f.cycle_id, f.reviewee, f.reviewer, f.role);
    END IF;
    INSERT INTO cycle_audit (cycle_id, action, actor, detail)
    VALUES (p_cycle, 'form_change', me,
            left(CASE WHEN p_yes THEN 'form reopened: ' ELSE 'request to reopen a form declined: ' END
                 || lower(f.reviewer) || ' → ' || lower(f.reviewee), 200));
    RETURN 'ok';
END $$;
REVOKE ALL ON FUNCTION decide_form_restore(uuid, text, text, text, boolean, text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION decide_form_restore(uuid, text, text, text, boolean, text) TO surveys_web;

-- The person is told that the form is open again, the same letter whether they had sent an answer or not.
CREATE FUNCTION form_reopened_waiting() RETURNS TABLE (cycle_id uuid, email text, day date)
    LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp AS $$
    SELECT r.cycle_id, lower(r.reviewer), max((r.restored_at AT TIME ZONE 'Europe/Kyiv')::date)
      FROM restored_form r
      JOIN cycle c ON c.id = r.cycle_id
     WHERE c.status = 'launched' AND c.closes_at > clock_timestamp()
       AND NOT EXISTS (SELECT 1 FROM cycle_cancel_request x WHERE x.cycle_id = c.id)
       AND NOT form_cancelled(r.cycle_id, r.reviewee, r.reviewer, r.role)
     GROUP BY r.cycle_id, lower(r.reviewer)
$$;
REVOKE ALL ON FUNCTION form_reopened_waiting() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION form_reopened_waiting() TO surveys_notify;

-- Who is told that a request waits: whoever can confirm it now, never who asked. `day` = when the newest of them was
-- asked for, so one letter goes out for it and none is repeated. Nothing about answers.
CREATE FUNCTION form_change_waiting() RETURNS TABLE (cycle_id uuid, email text, day date)
    LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp AS $$
    SELECT q.cycle_id, w.who, max((q.since AT TIME ZONE 'Europe/Kyiv')::date)
      FROM (SELECT f.cycle_id, f.reviewee, COALESCE(f.back_requested_by, f.requested_by) AS asker,
                   COALESCE(f.back_requested_at, f.requested_at) AS since
              FROM cancelled_form f
             WHERE f.confirmed_at IS NULL OR f.back_requested_by IS NOT NULL) q
      JOIN cycle c ON c.id = q.cycle_id
     CROSS JOIN LATERAL (
            SELECT cycle_manager_of(c.id, lower(q.reviewee))
             UNION SELECT c.late_approver
             UNION SELECT lower(d.work_email) FROM cycle_hr_viewer v JOIN directory d ON d.person_key = v.person_key
                    WHERE v.cycle_id = c.id) w(who)
     WHERE c.closes_at > clock_timestamp()
       AND NOT EXISTS (SELECT 1 FROM cycle_cancel_request x WHERE x.cycle_id = c.id)
       AND w.who IS NOT NULL AND w.who <> lower(q.asker)
       AND form_change_right(c.id, q.reviewee, w.who) = 'confirm'
     GROUP BY q.cycle_id, w.who
$$;
REVOKE ALL ON FUNCTION form_change_waiting() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION form_change_waiting() TO surveys_notify;

DO $$
DECLARE
    def text;
    newdef text;
BEGIN
    SELECT pg_get_constraintdef(oid) INTO def FROM pg_constraint
     WHERE conname = 'notify_outbox_kind_check' AND conrelid = 'notify_outbox'::regclass;
    newdef := regexp_replace(def, '\]\)\)\)\s*$', ', ''form_change_wait''::text, ''form_reopened''::text])))');
    IF def IS NULL OR newdef = def THEN
        RAISE EXCEPTION 'notify_outbox_kind_check has an unexpected shape: %', def;
    END IF;
    ALTER TABLE notify_outbox DROP CONSTRAINT notify_outbox_kind_check;
    EXECUTE 'ALTER TABLE notify_outbox ADD CONSTRAINT notify_outbox_kind_check ' || newdef;
END $$;

-- A request made while acting as somebody sends no letter (0218).
CREATE TRIGGER acted_mail_form AFTER INSERT ON cancelled_form FOR EACH ROW
    WHEN (coalesce(current_setting('surveys.act_as', true), '') <> '')
    EXECUTE FUNCTION acted_mail_mark('form_change_wait');

-- No new permit for a cancelled form (a permit taken before stays good: what it sends is counted).
CREATE FUNCTION issuance_not_cancelled() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER
    SET search_path = pg_catalog, public, pg_temp AS $$
BEGIN
    IF form_cancelled(NEW.cycle_id, NEW.reviewee, NEW.reviewer, NEW.role) THEN
        RAISE EXCEPTION 'this form is cancelled';
    END IF;
    RETURN NEW;
END $$;
REVOKE ALL ON FUNCTION issuance_not_cancelled() FROM PUBLIC;
CREATE TRIGGER issuance_not_cancelled BEFORE INSERT ON issuance
    FOR EACH ROW EXECUTE FUNCTION issuance_not_cancelled();

-- No second access to a cancelled form. SV102 = the refusal HR's screen words like every other outcome.
CREATE FUNCTION reissue_not_cancelled() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER
    SET search_path = pg_catalog, public, pg_temp AS $$
BEGIN
    IF form_cancelled(NEW.cycle_id, NEW.reviewee, NEW.reviewer, NEW.role) THEN
        RAISE EXCEPTION 'this form is cancelled' USING ERRCODE = 'SV102';
    END IF;
    RETURN NEW;
END $$;
REVOKE ALL ON FUNCTION reissue_not_cancelled() FROM PUBLIC;
CREATE TRIGGER reissue_not_cancelled BEFORE INSERT ON ballot_reissue
    FOR EACH ROW EXECUTE FUNCTION reissue_not_cancelled();

-- A second access raises the group's need by one, because the person could then answer twice. A form cancelled after it,
-- not sent and without a permit for the second access, can bring at most one answer: that one more is taken back, or
-- the hidden group would tell that the form had not been sent. For the aggregation job only.
CREATE FUNCTION cancelled_reissue_counts(p_cycle uuid) RETURNS TABLE (reviewee text, role text, r integer)
    LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp AS $$
    SELECT lower(b.reviewee), b.role, count(*)::integer
      FROM ballot_reissue b
      JOIN participant p ON (p.cycle_id, p.reviewee, p.reviewer, p.role) = (b.cycle_id, b.reviewee, b.reviewer, b.role)
     WHERE b.cycle_id = p_cycle AND NOT p.done AND form_cancelled(b.cycle_id, b.reviewee, b.reviewer, b.role)
       AND NOT EXISTS (SELECT 1 FROM issuance i WHERE (i.cycle_id, i.reviewee, i.reviewer, i.role)
                                                     = (b.cycle_id, b.reviewee, b.reviewer, b.role))
     GROUP BY lower(b.reviewee), b.role
$$;
REVOKE ALL ON FUNCTION cancelled_reissue_counts(uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION cancelled_reissue_counts(uuid) TO surveys_aggregate;

-- How many forms of each group are cancelled, whether sent or not, for the aggregation job only. A group that ever lost
-- one, also one taken back since (n = 0 then), is not shown from one or two answers (switch small_groups) and its report
-- keeps no number of answers: an earlier count or report could be compared.
CREATE FUNCTION cancelled_group_counts(p_cycle uuid) RETURNS TABLE (reviewee text, role text, n integer)
    LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp AS $$
    SELECT lower(x.reviewee), x.role, count(*) FILTER (WHERE x.out)::integer
      FROM (SELECT f.reviewee, f.role, true AS out FROM cancelled_form f
             WHERE f.cycle_id = p_cycle AND f.confirmed_at IS NOT NULL
             UNION ALL
            SELECT r.reviewee, r.role, false FROM restored_form r WHERE r.cycle_id = p_cycle) x
     GROUP BY lower(x.reviewee), x.role
$$;
REVOKE ALL ON FUNCTION cancelled_group_counts(uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION cancelled_group_counts(uuid) TO surveys_aggregate;

-- Participation by name (0206, after the close): a cancelled form is left out whether it was sent or not.
DO $$
DECLARE
    def text;
    newdef text;
BEGIN
    SELECT pg_get_functiondef('participation_list(text, uuid)'::regprocedure) INTO def;
    newdef := replace(def, 'AND NOT form_cannot_count(p.cycle_id, p.reviewer)',
                      'AND NOT form_cannot_count(p.cycle_id, p.reviewer) AND NOT form_cancelled(p.cycle_id, p.reviewee, p.reviewer, p.role)');
    IF newdef = def THEN
        RAISE EXCEPTION 'participation_list has an unexpected shape';
    END IF;
    EXECUTE newdef;
END $$;

DO $$
DECLARE
    def text;
    newdef text;
BEGIN
    SELECT pg_get_constraintdef(oid) INTO def FROM pg_constraint
     WHERE conname = 'cycle_audit_action_check' AND conrelid = 'cycle_audit'::regclass;
    newdef := regexp_replace(def, '\](\)+)\s*$', ', ''form_change''::text]\1');
    IF def IS NULL OR newdef = def THEN
        RAISE EXCEPTION 'cycle_audit_action_check has an unexpected shape: %', def;
    END IF;
    ALTER TABLE cycle_audit DROP CONSTRAINT cycle_audit_action_check;
    EXECUTE 'ALTER TABLE cycle_audit ADD CONSTRAINT cycle_audit_action_check ' || newdef;
END $$;
