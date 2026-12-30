-- Migration 0300 (a person opens their own report to one more reader, cycles with `owner_rules`). No BEGIN/COMMIT.
--
-- The link sharing of 0072 stays refused in these cycles (0194). This is a separate and narrower right: only the person
-- the report is about gives it; to one person of the approved HR list of the cycle, or to their direct manager when the
-- manager receives no report of theirs; with an end date of 90 days at most. A protected report (of a person of HR or one
-- named as protected) goes to the direct manager only. The web role writes nothing here: definer functions decide and
-- write. One view, `report_self_share_live`, is the only definition of "this access still works".

CREATE TABLE report_self_share (
    id               bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    cycle_id         uuid NOT NULL,
    reviewee         text NOT NULL,
    recipient_person text NOT NULL,
    kind             text NOT NULL CHECK (kind IN ('hr', 'manager')),
    created_at       timestamptz NOT NULL DEFAULT now(),
    until_day        date NOT NULL,       -- the last day it works, by Kyiv time
    ended_at         timestamptz,
    withdrawn        boolean NOT NULL DEFAULT false,  -- the person took it back; else ended because a condition was lost
    CHECK (until_day <= (created_at AT TIME ZONE 'Europe/Kyiv')::date + 90),
    FOREIGN KEY (cycle_id, reviewee) REFERENCES report (cycle_id, reviewee) ON DELETE CASCADE
);
CREATE INDEX report_self_share_report ON report_self_share (cycle_id, reviewee);
CREATE INDEX report_self_share_recipient ON report_self_share (recipient_person);

CREATE TABLE report_self_share_opening (
    id        bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    share_id  bigint NOT NULL REFERENCES report_self_share (id) ON DELETE CASCADE,
    opened_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX report_self_share_opening_share ON report_self_share_opening (share_id);

-- HR never reads such a report: protected when the cycle froze it so, or the person holds the HR right today.
CREATE FUNCTION report_self_share_protected(p_cycle uuid, p_person text) RETURNS boolean
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp AS $$
    SELECT report_is_protected(p_cycle, p_person)
        OR EXISTS (SELECT 1 FROM directory_grant g WHERE g.person_key = p_person AND g.scope = 'surveys_hr')
$$;

-- The person key of the direct manager of a person in today's directory.
CREATE FUNCTION report_self_share_boss(p_person text) RETURNS SETOF text
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp AS $$
    SELECT m.person_key FROM directory d JOIN directory m ON lower(m.work_email) = lower(d.manager_email)
     WHERE d.person_key = p_person AND m.person_key IS NOT NULL AND m.person_key <> p_person
$$;

-- The stored address of the report when the actor may open it to somebody: it is about them, published, in a finished 360
-- cycle with `owner_rules` whose access to reports is not closed and that is no trial. NULL otherwise.
CREATE FUNCTION report_self_share_mine(p_actor text, p_cycle uuid, p_reviewee text) RETURNS text
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp AS $$
    SELECT r.reviewee FROM report r JOIN cycle c ON c.id = r.cycle_id
      JOIN directory me ON lower(me.work_email) = lower(p_actor) AND me.person_key = r.reviewee_person
     WHERE r.cycle_id = p_cycle AND lower(r.reviewee) = lower(p_reviewee) AND r.released_at IS NOT NULL
       AND NOT r.reviewee_left AND c.owner_rules AND c.kind = '360' AND c.status IN ('closed', 'released')
       AND c.access_closed_at IS NULL AND c.trial_owner IS NULL
     LIMIT 1
$$;

-- Whom the person may open it to now: nobody who receives the report anyway.
CREATE FUNCTION report_self_share_choices(p_actor text, p_cycle uuid, p_reviewee text)
RETURNS TABLE (person_key text, email text, name text, kind text)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp AS $$
    WITH r AS (SELECT r.* FROM report r
                WHERE r.cycle_id = p_cycle AND r.reviewee = report_self_share_mine(p_actor, p_cycle, p_reviewee)),
    boss AS (SELECT b AS k FROM r, report_self_share_boss(r.reviewee_person) b),
    candidates AS (
        SELECT k, 'manager' AS kind FROM boss
        UNION ALL
        SELECT v.person_key, 'hr' FROM r JOIN cycle_hr_viewer v ON v.cycle_id = r.cycle_id
          JOIN directory_grant g ON g.person_key = v.person_key AND g.scope = 'surveys_hr'
         WHERE NOT report_self_share_protected(r.cycle_id, r.reviewee_person))
    SELECT DISTINCT ON (x.k) x.k, lower(d.work_email), COALESCE(d.display_name, d.work_email), x.kind
      FROM r CROSS JOIN candidates x JOIN directory d ON d.person_key = x.k
     WHERE x.k <> r.reviewee_person
       AND x.k IS DISTINCT FROM r.access_manager_person AND x.k IS DISTINCT FROM r.access_manager2_person
       AND NOT EXISTS (SELECT 1 FROM report_recipient rr WHERE rr.cycle_id = r.cycle_id
                          AND rr.reviewee = lower(r.reviewee) AND rr.person_key = x.k)
     ORDER BY x.k, x.kind DESC, lower(d.work_email)  -- the manager's narrower view when the person is both
$$;

CREATE VIEW report_self_share_live AS
    SELECT s.id, s.cycle_id, s.reviewee, s.recipient_person, s.kind, s.created_at, s.until_day
      FROM report_self_share s
      JOIN report r ON r.cycle_id = s.cycle_id AND r.reviewee = s.reviewee
      JOIN cycle c ON c.id = r.cycle_id
     WHERE s.ended_at IS NULL AND (now() AT TIME ZONE 'Europe/Kyiv')::date <= s.until_day
       AND r.released_at IS NOT NULL AND NOT r.reviewee_left AND c.owner_rules AND c.kind = '360'
       AND c.status IN ('closed', 'released') AND c.access_closed_at IS NULL AND c.trial_owner IS NULL
       AND EXISTS (SELECT 1 FROM directory d WHERE d.person_key = r.reviewee_person)
       AND EXISTS (SELECT 1 FROM directory d WHERE d.person_key = s.recipient_person)
       AND CASE s.kind WHEN 'hr' THEN
               NOT report_self_share_protected(c.id, r.reviewee_person)
               AND EXISTS (SELECT 1 FROM cycle_hr_viewer v WHERE v.cycle_id = c.id AND v.person_key = s.recipient_person)
               AND EXISTS (SELECT 1 FROM directory_grant g WHERE g.person_key = s.recipient_person
                              AND g.scope = 'surveys_hr')
           ELSE s.recipient_person IN (SELECT report_self_share_boss(r.reviewee_person)) END;

-- Who was ever given a report this way knows its figures: figures made of several reports count them (read only).
CREATE VIEW report_self_share_known AS SELECT cycle_id, reviewee, recipient_person FROM report_self_share;

-- 'ok' | 'refused' (not the person's to open) | 'protected' | 'recipient' | 'already' | 'date'
CREATE FUNCTION report_self_share_create(p_actor text, p_cycle uuid, p_reviewee text, p_recipient text, p_until date)
RETURNS text LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp AS $$
DECLARE
    who text := report_self_share_mine(p_actor, p_cycle, p_reviewee);
    today date := (now() AT TIME ZONE 'Europe/Kyiv')::date;
    target report%ROWTYPE;
    them record;
    new_id bigint;
BEGIN
    IF who IS NULL THEN
        RETURN 'refused';
    END IF;
    SELECT * INTO target FROM report r WHERE r.cycle_id = p_cycle AND r.reviewee = who FOR UPDATE;
    SELECT * INTO them FROM report_self_share_choices(p_actor, p_cycle, who) x
     WHERE x.email = lower(p_recipient);
    IF NOT FOUND THEN
        IF report_self_share_protected(p_cycle, target.reviewee_person) AND EXISTS (
                SELECT 1 FROM directory d WHERE lower(d.work_email) = lower(p_recipient)
                   AND (EXISTS (SELECT 1 FROM directory_grant g WHERE g.person_key = d.person_key AND g.scope = 'surveys_hr')
                        OR EXISTS (SELECT 1 FROM cycle_hr_viewer v WHERE v.cycle_id = p_cycle
                                      AND v.person_key = d.person_key))) THEN
            RETURN 'protected';
        END IF;
        RETURN 'recipient';
    END IF;
    IF p_until IS NULL OR p_until < today OR p_until > today + 90 THEN
        RETURN 'date';
    END IF;
    IF EXISTS (SELECT 1 FROM report_self_share_live l WHERE l.cycle_id = p_cycle AND l.reviewee = who
                  AND l.recipient_person = them.person_key) THEN
        RETURN 'already';
    END IF;
    INSERT INTO report_self_share (cycle_id, reviewee, recipient_person, kind, until_day)
    VALUES (p_cycle, who, them.person_key, them.kind, p_until) RETURNING id INTO new_id;
    INSERT INTO cycle_audit (cycle_id, action, actor, detail)
    VALUES (p_cycle, 'report_share', lower(p_actor), 'own share #' || new_id);
    RETURN 'ok';
END $$;

-- The person the report is about, whatever the state of the cycle: taking back only narrows.
CREATE FUNCTION report_self_share_withdraw(p_actor text, p_share bigint) RETURNS boolean
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp AS $$
DECLARE
    cid uuid;
BEGIN
    UPDATE report_self_share s SET ended_at = now(), withdrawn = true
      FROM report r JOIN directory me ON me.person_key = r.reviewee_person
     WHERE s.id = p_share AND s.ended_at IS NULL AND r.cycle_id = s.cycle_id AND r.reviewee = s.reviewee
       AND lower(me.work_email) = lower(p_actor)
    RETURNING s.cycle_id INTO cid;
    IF cid IS NULL THEN
        RETURN false;
    END IF;
    INSERT INTO cycle_audit (cycle_id, action, actor, detail)
    VALUES (cid, 'report_share_withdraw', lower(p_actor), 'own share #' || p_share);
    RETURN true;
END $$;

-- One opening by the reader: true and one row the person sees, only for the reader of a live access.
CREATE FUNCTION report_self_share_open(p_actor text, p_share bigint) RETURNS boolean
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp AS $$
BEGIN
    INSERT INTO report_self_share_opening (share_id)
    SELECT l.id FROM report_self_share_live l JOIN directory d ON d.person_key = l.recipient_person
     WHERE l.id = p_share AND lower(d.work_email) = lower(p_actor)
     LIMIT 1;
    RETURN FOUND;
END $$;

-- For the person the report is about: every access they gave, with its openings (Kyiv time), newest first.
CREATE FUNCTION report_self_share_history(p_actor text, p_cycle uuid, p_reviewee text)
RETURNS TABLE (id bigint, name text, kind text, created_at timestamptz, until_day date, ended_at timestamptz,
               withdrawn boolean, live boolean, opened text[])
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp AS $$
    SELECT s.id, (SELECT COALESCE(d.display_name, d.work_email) FROM directory d WHERE d.person_key = s.recipient_person
                   ORDER BY d.work_email LIMIT 1),
           s.kind, s.created_at, s.until_day, s.ended_at, s.withdrawn,
           EXISTS (SELECT 1 FROM report_self_share_live l WHERE l.id = s.id),
           ARRAY(SELECT to_char(o.opened_at AT TIME ZONE 'Europe/Kyiv', 'DD.MM.YYYY HH24:MI')
                   FROM report_self_share_opening o WHERE o.share_id = s.id ORDER BY o.opened_at, o.id)
      FROM report_self_share s JOIN report r ON r.cycle_id = s.cycle_id AND r.reviewee = s.reviewee
      JOIN directory me ON me.person_key = r.reviewee_person AND lower(me.work_email) = lower(p_actor)
     WHERE r.cycle_id = p_cycle AND lower(r.reviewee) = lower(p_reviewee)
     ORDER BY s.created_at DESC, s.id DESC
$$;

-- An access ends for good when a condition is lost, also if it comes back later. At COMMIT: the directory sync deletes
-- every row and inserts them again in one transaction.
CREATE FUNCTION report_self_share_sweep() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER
    SET search_path = pg_catalog, public, pg_temp AS $$
BEGIN
    UPDATE report_self_share s SET ended_at = now()
     WHERE s.ended_at IS NULL AND (now() AT TIME ZONE 'Europe/Kyiv')::date <= s.until_day
       AND NOT EXISTS (SELECT 1 FROM report_self_share_live l WHERE l.id = s.id);
    RETURN NULL;
END $$;
CREATE CONSTRAINT TRIGGER report_self_share_directory AFTER DELETE OR UPDATE ON directory
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW WHEN (OLD.person_key IS NOT NULL)
    EXECUTE FUNCTION report_self_share_sweep();
CREATE CONSTRAINT TRIGGER report_self_share_right AFTER DELETE OR UPDATE ON directory_grant
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW WHEN (OLD.scope = 'surveys_hr')
    EXECUTE FUNCTION report_self_share_sweep();
CREATE TRIGGER report_self_share_hr_list AFTER DELETE OR UPDATE ON cycle_hr_viewer
    FOR EACH STATEMENT EXECUTE FUNCTION report_self_share_sweep();
CREATE TRIGGER report_self_share_closed AFTER UPDATE OF access_closed_at ON cycle
    FOR EACH ROW WHEN (NEW.access_closed_at IS NOT NULL) EXECUTE FUNCTION report_self_share_sweep();

REVOKE ALL ON FUNCTION report_self_share_protected(uuid, text), report_self_share_boss(text),
    report_self_share_mine(text, uuid, text), report_self_share_choices(text, uuid, text),
    report_self_share_create(text, uuid, text, text, date), report_self_share_withdraw(text, bigint),
    report_self_share_open(text, bigint), report_self_share_history(text, uuid, text),
    report_self_share_sweep() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION report_self_share_protected(uuid, text), report_self_share_mine(text, uuid, text),
    report_self_share_choices(text, uuid, text), report_self_share_create(text, uuid, text, text, date),
    report_self_share_withdraw(text, bigint), report_self_share_open(text, bigint),
    report_self_share_history(text, uuid, text) TO surveys_web;
-- a view checks the functions it calls against whoever reads it
GRANT EXECUTE ON FUNCTION report_self_share_protected(uuid, text), report_self_share_boss(text)
    TO surveys_web, surveys_notify;
GRANT SELECT ON report_self_share_live TO surveys_web, surveys_notify;
GRANT SELECT ON report_self_share_known TO surveys_web;

-- The letter to the reader. The list is read from the live constraint and extended, as in 0072.
DO $$
DECLARE
    def text;
    newdef text;
BEGIN
    SELECT pg_get_constraintdef(oid) INTO def FROM pg_constraint
     WHERE conname = 'notify_outbox_kind_check' AND conrelid = 'notify_outbox'::regclass;
    newdef := regexp_replace(def, '\]\)\)\)\s*$', ', ''report_self_shared''::text])))');
    IF def IS NULL OR newdef = def THEN
        RAISE EXCEPTION 'notify_outbox_kind_check has an unexpected shape: %', def;
    END IF;
    ALTER TABLE notify_outbox DROP CONSTRAINT notify_outbox_kind_check;
    EXECUTE 'ALTER TABLE notify_outbox ADD CONSTRAINT notify_outbox_kind_check ' || newdef;
END $$;
