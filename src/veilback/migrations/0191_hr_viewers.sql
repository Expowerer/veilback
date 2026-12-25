-- Migration 0191 (who of HR sees scores in one cycle). No BEGIN/COMMIT (the applier wraps the file).
--
-- Only cycles with `owner_rules`. The administrator picks people in the draft; an empty list means nobody of HR sees a
-- score. After the launch the list and the protected people are frozen.

CREATE TABLE cycle_hr_viewer (
    cycle_id   uuid NOT NULL REFERENCES cycle (id) ON DELETE CASCADE,
    person_key text NOT NULL,
    added_by   text,  -- the signed-in address that put the person on the list
    PRIMARY KEY (cycle_id, person_key)
);
GRANT SELECT, INSERT, DELETE ON cycle_hr_viewer TO surveys_web;

-- The list is written in the draft only, and only with people who hold the HR right. The application may delete only from
-- a draft; the database's own clean-up functions and the retention job delete with the cycle's reports.
CREATE FUNCTION cycle_hr_viewer_draft() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER
    SET search_path = pg_catalog, public, pg_temp AS $$
BEGIN
    PERFORM 1 FROM cycle c WHERE c.id = NEW.cycle_id AND c.status = 'draft' FOR SHARE;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'who of HR sees scores is fixed at launch';
    END IF;
    IF NOT EXISTS (SELECT 1 FROM directory_grant g WHERE g.person_key = NEW.person_key AND g.scope = 'surveys_hr') THEN
        RAISE EXCEPTION 'only a person with the HR right can be on the list';
    END IF;
    RETURN NEW;
END $$;
REVOKE ALL ON FUNCTION cycle_hr_viewer_draft() FROM PUBLIC;
CREATE TRIGGER cycle_hr_viewer_draft BEFORE INSERT OR UPDATE ON cycle_hr_viewer
    FOR EACH ROW EXECUTE FUNCTION cycle_hr_viewer_draft();

-- Not a definer function: `current_user` has to be the role that writes.
CREATE FUNCTION cycle_access_delete_draft() RETURNS trigger LANGUAGE plpgsql
    SET search_path = pg_catalog, public, pg_temp AS $$
BEGIN
    IF current_user = 'surveys_web' AND EXISTS (SELECT 1 FROM cycle c WHERE c.id = OLD.cycle_id AND c.status <> 'draft') THEN
        RAISE EXCEPTION 'who sees the reports is fixed at launch';
    END IF;
    RETURN OLD;
END $$;
REVOKE ALL ON FUNCTION cycle_access_delete_draft() FROM PUBLIC;
CREATE TRIGGER cycle_hr_viewer_delete BEFORE DELETE ON cycle_hr_viewer
    FOR EACH ROW EXECUTE FUNCTION cycle_access_delete_draft();

-- The protected people: the administrator adds in the draft (and may take back an own addition there); the launch adds
-- everybody on the HR list and everybody with the HR right.
GRANT INSERT, DELETE ON cycle_protected_person TO surveys_web;
CREATE FUNCTION cycle_protected_person_draft() RETURNS trigger LANGUAGE plpgsql
    SET search_path = pg_catalog, public, pg_temp AS $$
BEGIN
    IF current_user = 'surveys_web' THEN
        PERFORM 1 FROM cycle c WHERE c.id = NEW.cycle_id AND c.status = 'draft';
        IF NOT FOUND THEN
            RAISE EXCEPTION 'the protected people are fixed at launch';
        END IF;
    END IF;
    RETURN NEW;
END $$;
REVOKE ALL ON FUNCTION cycle_protected_person_draft() FROM PUBLIC;
CREATE TRIGGER cycle_protected_person_draft BEFORE INSERT OR UPDATE ON cycle_protected_person
    FOR EACH ROW EXECUTE FUNCTION cycle_protected_person_draft();
CREATE TRIGGER cycle_protected_person_delete BEFORE DELETE ON cycle_protected_person
    FOR EACH ROW EXECUTE FUNCTION cycle_access_delete_draft();

-- After `cycle_a_owner_rules` and before `cycle_fix_recipients` (name order): the recipients are checked against it.
CREATE FUNCTION cycle_b_protect() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER
    SET search_path = pg_catalog, public, pg_temp AS $$
BEGIN
    IF OLD.status = 'draft' AND NEW.owner_rules THEN
        INSERT INTO cycle_protected_person (cycle_id, person_key)
        SELECT NEW.id, v.person_key FROM cycle_hr_viewer v WHERE v.cycle_id = NEW.id
        UNION SELECT NEW.id, g.person_key FROM directory_grant g WHERE g.scope = 'surveys_hr'
        ON CONFLICT DO NOTHING;
    END IF;
    RETURN NEW;
END $$;
REVOKE ALL ON FUNCTION cycle_b_protect() FROM PUBLIC;
CREATE TRIGGER cycle_b_protect BEFORE UPDATE OF status ON cycle FOR EACH ROW EXECUTE FUNCTION cycle_b_protect();

-- A person of HR added to a running cycle is protected too.
CREATE FUNCTION participant_late_protect() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER
    SET search_path = pg_catalog, public, pg_temp AS $$
BEGIN
    INSERT INTO cycle_protected_person (cycle_id, person_key)
    SELECT c.id, d.person_key FROM cycle c JOIN directory d ON lower(d.work_email) = lower(NEW.reviewee)
      JOIN directory_grant g ON g.person_key = d.person_key AND g.scope = 'surveys_hr'
     WHERE c.id = NEW.cycle_id AND c.status <> 'draft' AND c.owner_rules
    ON CONFLICT DO NOTHING;
    RETURN NULL;
END $$;
REVOKE ALL ON FUNCTION participant_late_protect() FROM PUBLIC;
CREATE TRIGGER participant_late_protect AFTER INSERT ON participant
    FOR EACH ROW WHEN (NEW.role = 'self') EXECUTE FUNCTION participant_late_protect();

-- The one rule for "may this signed-in address see the scores of this report as HR". `p_reviewee` = `report.reviewee`.
-- A cycle launched before: the HR right (and never one's own report before it is opened). Otherwise: never a protected
-- report (first), on the list of this cycle, holding the right today, and not one's own.
CREATE FUNCTION hr_sees_scores(p_actor text, p_cycle uuid, p_reviewee text) RETURNS boolean
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp AS $$
    SELECT EXISTS (
        SELECT 1 FROM report r JOIN cycle c ON c.id = r.cycle_id
          JOIN directory me ON lower(me.work_email) = lower(p_actor)
         WHERE r.cycle_id = p_cycle AND lower(r.reviewee) = lower(p_reviewee)
           AND c.archived_at IS NULL AND c.status IN ('closed', 'released')
           AND CASE WHEN c.owner_rules THEN
                   NOT report_is_protected(c.id, r.reviewee_person)
                   AND NOT EXISTS (SELECT 1 FROM directory_grant h  -- of HR today, frozen as protected or not
                                    WHERE h.person_key = r.reviewee_person AND h.scope = 'surveys_hr')
                   AND me.person_key IS DISTINCT FROM r.reviewee_person AND lower(r.reviewee) <> lower(p_actor)
                   AND EXISTS (SELECT 1 FROM cycle_hr_viewer v WHERE v.cycle_id = c.id AND v.person_key = me.person_key)
               ELSE r.released_at IS NOT NULL OR me.person_key IS DISTINCT FROM r.reviewee_person END
           AND EXISTS (SELECT 1 FROM directory_grant g WHERE g.person_key = me.person_key AND g.scope = 'surveys_hr'))
$$;
REVOKE ALL ON FUNCTION hr_sees_scores(text, uuid, text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION hr_sees_scores(text, uuid, text) TO surveys_web;

-- Who approved the choice is a person of the directory: `access_confirmed_by` holds the name, these two the person key and
-- the address of whoever saved it. The application cannot name the one who saves.
ALTER TABLE cycle ADD COLUMN access_confirmed_person text, ADD COLUMN access_confirmed_actor text;
CREATE OR REPLACE VIEW view_as.cycle AS SELECT * FROM public.cycle;

-- Not definer functions: `current_user` has to be the role that writes.
CREATE FUNCTION cycle_c_approver() RETURNS trigger LANGUAGE plpgsql
    SET search_path = pg_catalog, public, pg_temp AS $$
BEGIN
    IF current_user = 'surveys_web' AND NEW.access_confirmed_at IS NOT NULL
       AND (NEW.access_confirmed_at, NEW.access_confirmed_by, NEW.access_confirmed_person, NEW.access_confirmed_actor)
           IS DISTINCT FROM
           (OLD.access_confirmed_at, OLD.access_confirmed_by, OLD.access_confirmed_person, OLD.access_confirmed_actor) THEN
        IF NEW.access_confirmed_actor IS NULL OR NOT EXISTS (SELECT 1 FROM directory d
                WHERE d.person_key = NEW.access_confirmed_person AND d.display_name = NEW.access_confirmed_by) THEN
            RAISE EXCEPTION 'the choice is approved by a person of the directory';
        END IF;
        IF NOT administers(NEW.access_confirmed_actor, NEW.id) THEN  -- 0207
            RAISE EXCEPTION 'only an administrator of the cycle chooses who sees its reports';
        END IF;
        IF EXISTS (SELECT 1 FROM directory d WHERE lower(d.work_email) = lower(NEW.access_confirmed_actor)
                    AND d.person_key = NEW.access_confirmed_person) THEN
            RAISE EXCEPTION 'nobody approves their own choice';
        END IF;
    END IF;
    IF OLD.status <> 'draft' AND (NEW.access_confirmed_person, NEW.access_confirmed_actor)
                                 IS DISTINCT FROM (OLD.access_confirmed_person, OLD.access_confirmed_actor) THEN
        RAISE EXCEPTION 'who sees the reports is fixed at launch';
    END IF;
    RETURN NEW;
END $$;
REVOKE ALL ON FUNCTION cycle_c_approver() FROM PUBLIC;
CREATE TRIGGER cycle_c_approver BEFORE UPDATE ON cycle FOR EACH ROW EXECUTE FUNCTION cycle_c_approver();

CREATE FUNCTION cycle_hr_viewer_author() RETURNS trigger LANGUAGE plpgsql
    SET search_path = pg_catalog, public, pg_temp AS $$
BEGIN
    IF current_user = 'surveys_web' AND NEW.added_by IS NULL THEN
        RAISE EXCEPTION 'who put the person on the list is recorded';
    END IF;
    IF current_user = 'surveys_web' AND NOT administers(NEW.added_by, NEW.cycle_id) THEN  -- 0207
        RAISE EXCEPTION 'only an administrator of the cycle chooses who sees its reports';
    END IF;
    RETURN NEW;
END $$;
REVOKE ALL ON FUNCTION cycle_hr_viewer_author() FROM PUBLIC;
CREATE TRIGGER cycle_hr_viewer_author BEFORE INSERT ON cycle_hr_viewer
    FOR EACH ROW EXECUTE FUNCTION cycle_hr_viewer_author();

-- One letter at the launch to the person who approved: the sender's kind (its text is made from `access_facts`, 0193).
DO $$
DECLARE
    def text;
    newdef text;
BEGIN
    SELECT pg_get_constraintdef(oid) INTO def FROM pg_constraint
     WHERE conname = 'notify_outbox_kind_check' AND conrelid = 'notify_outbox'::regclass;
    newdef := regexp_replace(def, '\]\)\)\)\s*$', ', ''access_approval''::text])))');
    IF def IS NULL OR newdef = def THEN
        RAISE EXCEPTION 'notify_outbox_kind_check has an unexpected shape: %', def;
    END IF;
    ALTER TABLE notify_outbox DROP CONSTRAINT notify_outbox_kind_check;
    EXECUTE 'ALTER TABLE notify_outbox ADD CONSTRAINT notify_outbox_kind_check ' || newdef;
END $$;

-- Retention: both lists live as long as the reports of the cycle.
GRANT SELECT (cycle_id), DELETE ON cycle_hr_viewer TO surveys_retention;
GRANT SELECT (cycle_id), DELETE ON cycle_protected_person TO surveys_retention;

-- The letter that asks to confirm reading (cycles with `owner_rules` and the request on).
GRANT SELECT (ack_enabled) ON cycle TO surveys_notify;
