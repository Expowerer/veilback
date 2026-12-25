-- Migration 0192 (who receives a report). No BEGIN/COMMIT (the applier wraps the file).
--
-- With `owner_rules` only what was chosen in the draft counts: the direct manager, the second manager, other named people,
-- or nobody. A missing choice means nobody; the directory's manager is never taken instead. The choice of the managers is
-- the row of `manager_recipient_choice` (0104), now meaning "decided"; named people are kept beside it.

-- Several rows per report. The old key allowed the same person as manager and second manager (never offered, but keep the
-- upgrade safe): the second row gives no further access.
DELETE FROM report_recipient x WHERE x.role = 'manager2' AND EXISTS (SELECT 1 FROM report_recipient y
    WHERE y.cycle_id = x.cycle_id AND y.reviewee = x.reviewee AND y.person_key = x.person_key AND y.role = 'manager');
ALTER TABLE report_recipient DROP CONSTRAINT report_recipient_role_check;
ALTER TABLE report_recipient ADD CONSTRAINT report_recipient_role_check CHECK (role IN ('manager', 'manager2', 'named'));
ALTER TABLE report_recipient DROP CONSTRAINT report_recipient_pkey;
ALTER TABLE report_recipient ADD PRIMARY KEY (cycle_id, reviewee, person_key);
CREATE UNIQUE INDEX report_recipient_one_role ON report_recipient (cycle_id, reviewee, role) WHERE role <> 'named';

CREATE TABLE report_recipient_named (
    cycle_id   uuid NOT NULL REFERENCES cycle (id) ON DELETE CASCADE,
    reviewee   text NOT NULL CHECK (reviewee = lower(reviewee)),
    person_key text NOT NULL,
    added_by   text,  -- the signed-in address that named the person
    PRIMARY KEY (cycle_id, reviewee, person_key)
);
GRANT SELECT, INSERT, DELETE ON report_recipient_named TO surveys_web;
CREATE TRIGGER report_recipient_named_draft BEFORE INSERT OR UPDATE ON report_recipient_named
    FOR EACH ROW EXECUTE FUNCTION manager_recipient_choice_draft();
CREATE TRIGGER report_recipient_named_delete BEFORE DELETE ON report_recipient_named
    FOR EACH ROW EXECUTE FUNCTION cycle_access_delete_draft();

-- Nobody names themself as an "other named person" (as the direct or second manager they stay possible).
-- Not a definer function: `current_user` has to be the role that writes.
CREATE FUNCTION report_recipient_named_not_self() RETURNS trigger LANGUAGE plpgsql
    SET search_path = pg_catalog, public, pg_temp AS $$
BEGIN
    IF current_user = 'surveys_web' AND (NEW.added_by IS NULL OR EXISTS (SELECT 1 FROM directory d
            WHERE lower(d.work_email) = lower(NEW.added_by) AND d.person_key = NEW.person_key)) THEN
        RAISE EXCEPTION 'nobody names themself as a recipient';
    END IF;
    IF current_user = 'surveys_web' AND NOT administers(NEW.added_by, NEW.cycle_id) THEN  -- 0207
        RAISE EXCEPTION 'only an administrator of the cycle chooses who sees its reports';
    END IF;
    RETURN NEW;
END $$;
REVOKE ALL ON FUNCTION report_recipient_named_not_self() FROM PUBLIC;
CREATE TRIGGER report_recipient_named_not_self BEFORE INSERT ON report_recipient_named
    FOR EACH ROW EXECUTE FUNCTION report_recipient_named_not_self();

-- A protected report goes to the person's direct manager or to nobody, whatever was chosen and whoever writes.
CREATE FUNCTION report_recipient_protected() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER
    SET search_path = pg_catalog, public, pg_temp AS $$
BEGIN
    IF NEW.role <> 'manager' AND EXISTS (SELECT 1 FROM cycle_protected_person x
            JOIN directory d ON d.person_key = x.person_key
           WHERE x.cycle_id = NEW.cycle_id AND lower(d.work_email) = NEW.reviewee) THEN
        RAISE EXCEPTION 'the report about a person of HR goes to the direct manager only';
    END IF;
    RETURN NEW;
END $$;
REVOKE ALL ON FUNCTION report_recipient_protected() FROM PUBLIC;
CREATE TRIGGER report_recipient_protected BEFORE INSERT OR UPDATE ON report_recipient
    FOR EACH ROW EXECUTE FUNCTION report_recipient_protected();

CREATE FUNCTION snapshot_chosen_recipients(p_cycle uuid, p_reviewee text) RETURNS void
    LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp AS $$
DECLARE
    who text := lower(p_reviewee);
    one boolean;
    two boolean;
BEGIN
    SELECT open_first, open_second INTO one, two FROM manager_recipient_choice
     WHERE cycle_id = p_cycle AND reviewee = who;
    IF NOT FOUND THEN
        RETURN;
    END IF;
    INSERT INTO report_recipient (cycle_id, reviewee, role, person_key)
    SELECT p_cycle, who, p.role, d.person_key FROM participant p
      JOIN directory d ON lower(d.work_email) = lower(p.reviewer)
     WHERE p.cycle_id = p_cycle AND lower(p.reviewee) = who AND lower(d.work_email) <> who AND d.person_key IS NOT NULL
       AND ((p.role = 'manager' AND one) OR (p.role = 'manager2' AND two))
     ORDER BY p.role, d.work_email
    ON CONFLICT DO NOTHING;
    INSERT INTO report_recipient (cycle_id, reviewee, role, person_key)
    SELECT p_cycle, who, 'named', n.person_key FROM report_recipient_named n
     WHERE n.cycle_id = p_cycle AND n.reviewee = who
       AND n.person_key NOT IN (SELECT d.person_key FROM directory d
                                 WHERE lower(d.work_email) = who AND d.person_key IS NOT NULL)
    ON CONFLICT DO NOTHING;
END $$;
REVOKE ALL ON FUNCTION snapshot_chosen_recipients(uuid, text) FROM PUBLIC;

-- The 0104 definition; a person added to a running cycle with `owner_rules` gets only what was chosen for them.
CREATE OR REPLACE FUNCTION snapshot_report_recipients(p_cycle uuid, p_reviewee text) RETURNS void
    LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp AS $$
DECLARE
    who text := lower(p_reviewee);
    one boolean;
    two boolean;
    address text;
BEGIN
    IF EXISTS (SELECT 1 FROM cycle c WHERE c.id = p_cycle AND c.owner_rules) THEN
        PERFORM snapshot_chosen_recipients(p_cycle, p_reviewee);
        RETURN;
    END IF;
    SELECT open_first, open_second INTO one, two FROM manager_recipient_choice
     WHERE cycle_id = p_cycle AND reviewee = who;
    IF coalesce(one, true) THEN
        SELECT min(lower(p.reviewer)) INTO address FROM participant p
         WHERE p.cycle_id = p_cycle AND lower(p.reviewee) = who AND p.role = 'manager';
        IF address IS NULL THEN
            SELECT lower(d.manager_email) INTO address FROM directory d WHERE lower(d.work_email) = who
             ORDER BY d.work_email LIMIT 1;
        END IF;
        INSERT INTO report_recipient (cycle_id, reviewee, role, person_key)
        SELECT p_cycle, who, 'manager', d.person_key FROM directory d
         WHERE lower(d.work_email) = address AND address <> who AND d.person_key IS NOT NULL
         ORDER BY d.work_email LIMIT 1 ON CONFLICT DO NOTHING;
    END IF;
    IF two THEN
        INSERT INTO report_recipient (cycle_id, reviewee, role, person_key)
        SELECT p_cycle, who, 'manager2', d.person_key FROM participant p
          JOIN directory d ON lower(d.work_email) = lower(p.reviewer)
         WHERE p.cycle_id = p_cycle AND lower(p.reviewee) = who AND p.role = 'manager2' AND d.person_key IS NOT NULL
         LIMIT 1 ON CONFLICT DO NOTHING;
    END IF;
END $$;

-- The 0104 definition; at the launch the flag is in NEW only (the stored row is still the old one).
CREATE OR REPLACE FUNCTION cycle_fix_recipients() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER
    SET search_path = pg_catalog, public, pg_temp AS $$
BEGIN
    IF OLD.status <> 'draft' THEN
        IF NEW.recipients_fixed IS DISTINCT FROM OLD.recipients_fixed THEN
            RAISE EXCEPTION 'who opens the reports is fixed at launch';
        END IF;
    ELSIF NEW.status = 'launched' AND NEW.kind = '360' THEN
        NEW.recipients_fixed := true;
        IF NEW.owner_rules THEN
            PERFORM snapshot_chosen_recipients(NEW.id, x.who)
               FROM (SELECT DISTINCT lower(reviewee) AS who FROM participant WHERE cycle_id = NEW.id) x;
        ELSE
            PERFORM snapshot_report_recipients(NEW.id, x.who)
               FROM (SELECT DISTINCT lower(reviewee) AS who FROM participant WHERE cycle_id = NEW.id) x;
        END IF;
    END IF;
    RETURN NEW;
END $$;

-- Retention: the chosen people go with the participation; named recipients of a report stay as long as the reports do
-- (the job's steps say so).
GRANT SELECT (cycle_id), DELETE ON report_recipient_named TO surveys_retention;
GRANT SELECT (role) ON report_recipient TO surveys_retention;
