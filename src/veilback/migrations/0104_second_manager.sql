-- Migration 0104 (a second manager; report recipients fixed at launch). No BEGIN/COMMIT (the applier wraps the file).
--
-- 1. `participant.role` 'manager2' = the second manager of a person in this cycle. A ballot names the role and nothing
--    else, so the two managers' answers are told apart by role. There is no own signing key: a `manager2` ballot is signed
--    with the `manager` key under its own public metadata, so the key set and its launch code stay as they are.
ALTER TABLE participant DROP CONSTRAINT participant_role_check;
ALTER TABLE participant ADD CONSTRAINT participant_role_check
    CHECK (role IN ('self', 'manager', 'manager2', 'peer', 'report'));
ALTER TABLE issuance DROP CONSTRAINT issuance_role_check;
ALTER TABLE issuance ADD CONSTRAINT issuance_role_check
    CHECK (role IN ('self', 'manager', 'manager2', 'peer', 'report'));

CREATE UNIQUE INDEX participant_one_second_manager ON participant (cycle_id, lower(reviewee)) WHERE role = 'manager2';

-- A second manager is a directory person, not the reviewee, and has no other place among the reviewers of that person,
-- nor the reviewee among theirs as a colleague.
CREATE FUNCTION participant_second_manager() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER
    SET search_path = pg_catalog, public, pg_temp AS $$
BEGIN
    IF NEW.role = 'manager2' THEN
        IF lower(NEW.reviewer) = lower(NEW.reviewee)
           OR NOT EXISTS (SELECT 1 FROM directory d WHERE lower(d.work_email) = lower(NEW.reviewer))
           OR EXISTS (SELECT 1 FROM participant p WHERE p.cycle_id = NEW.cycle_id
                       AND ((lower(p.reviewee) = lower(NEW.reviewee) AND lower(p.reviewer) = lower(NEW.reviewer)
                             AND p.role <> 'manager2')
                         OR (p.role = 'peer' AND lower(p.reviewee) = lower(NEW.reviewer)
                             AND lower(p.reviewer) = lower(NEW.reviewee)))) THEN
            RAISE EXCEPTION 'this person cannot be the second manager' USING ERRCODE = 'check_violation';
        END IF;
    ELSIF EXISTS (SELECT 1 FROM participant p WHERE p.cycle_id = NEW.cycle_id AND p.role = 'manager2'
                   AND ((lower(p.reviewee) = lower(NEW.reviewee) AND lower(p.reviewer) = lower(NEW.reviewer))
                     OR (NEW.role = 'peer' AND lower(p.reviewee) = lower(NEW.reviewer)
                         AND lower(p.reviewer) = lower(NEW.reviewee)))) THEN
        RAISE EXCEPTION 'this person is the second manager' USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END $$;
REVOKE ALL ON FUNCTION participant_second_manager() FROM PUBLIC;
CREATE TRIGGER participant_second_manager BEFORE INSERT OR UPDATE OF reviewee, reviewer, role ON participant
    FOR EACH ROW EXECUTE FUNCTION participant_second_manager();

-- 2. Which managers will open a report. Chosen in the draft (no row = the manager only), copied to persons at launch.
CREATE TABLE manager_recipient_choice (
    cycle_id      uuid NOT NULL REFERENCES cycle (id) ON DELETE CASCADE,
    reviewee      text NOT NULL CHECK (reviewee = lower(reviewee)),
    open_first    boolean NOT NULL DEFAULT true,
    open_second   boolean NOT NULL DEFAULT false,
    PRIMARY KEY (cycle_id, reviewee)
);
GRANT SELECT, INSERT, UPDATE ON manager_recipient_choice TO surveys_web;

CREATE FUNCTION manager_recipient_choice_draft() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER
    SET search_path = pg_catalog, public, pg_temp AS $$
BEGIN
    PERFORM 1 FROM cycle c WHERE c.id = NEW.cycle_id AND c.status = 'draft' FOR SHARE;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'who opens the reports is fixed at launch';
    END IF;
    RETURN NEW;
END $$;
REVOKE ALL ON FUNCTION manager_recipient_choice_draft() FROM PUBLIC;
CREATE TRIGGER manager_recipient_choice_draft BEFORE INSERT OR UPDATE ON manager_recipient_choice
    FOR EACH ROW EXECUTE FUNCTION manager_recipient_choice_draft();

-- Written only by the two triggers below: no role has INSERT, UPDATE on it. `reviewee` is lower case.
CREATE TABLE report_recipient (
    cycle_id   uuid NOT NULL REFERENCES cycle (id) ON DELETE CASCADE,
    reviewee   text NOT NULL,
    role       text NOT NULL CHECK (role IN ('manager', 'manager2')),
    person_key text NOT NULL,
    PRIMARY KEY (cycle_id, reviewee, role)
);
GRANT SELECT ON report_recipient TO surveys_web;

-- false = a cycle launched before this migration: the manager at the time of publication, and HR may name another.
ALTER TABLE cycle ADD COLUMN recipients_fixed boolean NOT NULL DEFAULT false;
-- view_as.cycle is `SELECT *`, expanded when the view was made: repeat it after adding a column (see 0061).
CREATE OR REPLACE VIEW view_as.cycle AS SELECT * FROM public.cycle;

-- The manager of the cycle, else (none is asked) the directory's; the second manager only when ticked.
CREATE FUNCTION snapshot_report_recipients(p_cycle uuid, p_reviewee text) RETURNS void
    LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp AS $$
DECLARE
    who text := lower(p_reviewee);
    one boolean;
    two boolean;
    address text;
BEGIN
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
REVOKE ALL ON FUNCTION snapshot_report_recipients(uuid, text) FROM PUBLIC;

CREATE FUNCTION cycle_fix_recipients() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER
    SET search_path = pg_catalog, public, pg_temp AS $$
BEGIN
    IF OLD.status <> 'draft' THEN
        IF NEW.recipients_fixed IS DISTINCT FROM OLD.recipients_fixed THEN
            RAISE EXCEPTION 'who opens the reports is fixed at launch';
        END IF;
    ELSIF NEW.status = 'launched' AND NEW.kind = '360' THEN
        NEW.recipients_fixed := true;
        PERFORM snapshot_report_recipients(NEW.id, x.who)
           FROM (SELECT DISTINCT lower(reviewee) AS who FROM participant WHERE cycle_id = NEW.id) x;
    END IF;
    RETURN NEW;
END $$;
REVOKE ALL ON FUNCTION cycle_fix_recipients() FROM PUBLIC;
CREATE TRIGGER cycle_fix_recipients BEFORE UPDATE OF status, recipients_fixed ON cycle
    FOR EACH ROW EXECUTE FUNCTION cycle_fix_recipients();

-- A person added after launch (0087) gets their recipient in the same step: at commit, when their whole set is there.
-- A manager added later for someone already under review is never a recipient.
CREATE FUNCTION participant_late_recipient() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER
    SET search_path = pg_catalog, public, pg_temp AS $$
BEGIN
    IF EXISTS (SELECT 1 FROM cycle c WHERE c.id = NEW.cycle_id AND c.status = 'launched' AND c.recipients_fixed) THEN
        PERFORM snapshot_report_recipients(NEW.cycle_id, NEW.reviewee);
    END IF;
    RETURN NULL;
END $$;
REVOKE ALL ON FUNCTION participant_late_recipient() FROM PUBLIC;
CREATE CONSTRAINT TRIGGER participant_late_recipient AFTER INSERT ON participant DEFERRABLE INITIALLY DEFERRED
    FOR EACH ROW WHEN (NEW.role = 'self') EXECUTE FUNCTION participant_late_recipient();

-- 3. A published report: up to two persons who open it as managers.
ALTER TABLE report ADD COLUMN access_manager2 text;
ALTER TABLE report ADD COLUMN access_manager2_person text;

-- Fires after report_release_access and report_release_person (same event, name order) and replaces what they set.
-- A recipient who has left is not replaced.
CREATE FUNCTION report_release_recipients() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER
    SET search_path = pg_catalog, public, pg_temp AS $$
DECLARE
    found record;
BEGIN
    IF NOT EXISTS (SELECT 1 FROM cycle c WHERE c.id = NEW.cycle_id AND c.recipients_fixed) THEN
        RETURN NEW;
    END IF;
    NEW.access_manager := NULL;
    NEW.access_manager_person := NULL;
    NEW.access_manager2 := NULL;
    NEW.access_manager2_person := NULL;
    IF NEW.reviewee_left THEN
        RETURN NEW;
    END IF;
    FOR found IN
        SELECT DISTINCT ON (x.role) x.role, x.person_key, lower(d.work_email) AS email
          FROM report_recipient x JOIN directory d ON d.person_key = x.person_key
         WHERE x.cycle_id = NEW.cycle_id AND x.reviewee = lower(NEW.reviewee)
         ORDER BY x.role, d.work_email
    LOOP
        IF found.role = 'manager' THEN
            NEW.access_manager := found.email;
            NEW.access_manager_person := found.person_key;
        ELSE
            NEW.access_manager2 := found.email;
            NEW.access_manager2_person := found.person_key;
        END IF;
    END LOOP;
    RETURN NEW;
END $$;
REVOKE ALL ON FUNCTION report_release_recipients() FROM PUBLIC;
CREATE TRIGGER report_release_recipients BEFORE UPDATE OF released_at ON report
    FOR EACH ROW WHEN (OLD.released_at IS NULL AND NEW.released_at IS NOT NULL)
    EXECUTE FUNCTION report_release_recipients();

-- HR names another manager only for a cycle launched before this migration.
CREATE OR REPLACE FUNCTION report_access_override_guard() RETURNS trigger LANGUAGE plpgsql
    SET search_path = pg_catalog, public, pg_temp AS $$
BEGIN
    IF EXISTS (SELECT 1 FROM cycle c WHERE c.id = NEW.cycle_id AND c.recipients_fixed) THEN
        RAISE EXCEPTION 'who opens the reports of this cycle was fixed at launch';
    END IF;
    IF EXISTS (SELECT 1 FROM report r WHERE r.cycle_id = NEW.cycle_id AND lower(r.reviewee) = lower(NEW.reviewee)
                  AND r.released_at IS NOT NULL) THEN
        RAISE EXCEPTION 'the report is already released: its manager access is fixed (rule R2)';
    END IF;
    RETURN NEW;
END $$;

-- The 0079 definition with the second recipient.
CREATE OR REPLACE FUNCTION report_share_relation(p_actor text, p_cycle uuid, p_reviewee text) RETURNS text
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp AS $$
    SELECT CASE WHEN me.person_key = r.reviewee_person THEN 'reviewee'
                WHEN me.person_key IN (r.access_manager_person, r.access_manager2_person) THEN 'manager' END
      FROM report r JOIN cycle c ON c.id = r.cycle_id
      JOIN directory me ON lower(me.work_email) = lower(p_actor)
     WHERE r.cycle_id = p_cycle AND lower(r.reviewee) = lower(p_reviewee)
       AND r.released_at IS NOT NULL AND c.status IN ('closed', 'released') AND c.kind = '360'
       AND c.report_access_level IN ('share', 'full') AND c.share_announced AND NOT r.reviewee_left
       AND EXISTS (SELECT 1 FROM directory d WHERE d.person_key = r.reviewee_person)
     LIMIT 1
$$;

-- Retention (0047): both tables carry names of persons and go with the participation of an aggregated cycle.
GRANT SELECT (cycle_id), DELETE ON manager_recipient_choice TO surveys_retention;
GRANT SELECT (cycle_id), DELETE ON report_recipient TO surveys_retention;

-- The launch mail says that two managers sign their scores where the cycle has a second manager.
GRANT SELECT (role) ON participant TO surveys_notify;
