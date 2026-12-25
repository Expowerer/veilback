-- Migration 0120 (HR checks a finished report before anybody else gets it). No BEGIN/COMMIT (the applier wraps the file).
--
-- `report.released_at` keeps its meaning: the person the report is about has it. New, only in a cycle launched from this
-- version on (`cycle.report_check`):
--   built      -> only `surveys_hr` reads it, never about themselves;
--   checked_at -> the managers fixed at launch read it too; the mark can be taken back while the person has no access;
--   released_at -> the person reads it; only a checked report gets here, and nothing is taken back any more.
-- A cycle launched before keeps one step: published = the person and the manager at the same moment.

-- 1. The cycle: `report_check` is set by the launch, `ack_enabled` (is the person asked to confirm reading) in the draft.
ALTER TABLE cycle ADD COLUMN report_check boolean NOT NULL DEFAULT false;
ALTER TABLE cycle ADD COLUMN ack_enabled boolean NOT NULL DEFAULT true;
-- view_as.cycle is `SELECT *`, expanded when the view was made: repeat it after adding a column (see 0061).
CREATE OR REPLACE VIEW view_as.cycle AS SELECT * FROM public.cycle;

CREATE FUNCTION cycle_report_check_at_launch() RETURNS trigger LANGUAGE plpgsql
    SET search_path = pg_catalog, public, pg_temp AS $$
BEGIN
    IF OLD.status <> 'draft' THEN
        IF NEW.report_check IS DISTINCT FROM OLD.report_check OR NEW.ack_enabled IS DISTINCT FROM OLD.ack_enabled THEN
            RAISE EXCEPTION 'the report steps of a cycle are fixed at launch';
        END IF;
    ELSE
        NEW.report_check := NEW.status = 'launched' AND NEW.kind = '360';
    END IF;
    RETURN NEW;
END $$;
REVOKE ALL ON FUNCTION cycle_report_check_at_launch() FROM PUBLIC;
CREATE TRIGGER cycle_report_check_at_launch BEFORE UPDATE OF status, report_check, ack_enabled ON cycle
    FOR EACH ROW EXECUTE FUNCTION cycle_report_check_at_launch();

-- 2. The report: the mark and HR's optional «general description» (encrypted like the rest of the report, 0095).
ALTER TABLE report ADD COLUMN checked_at timestamptz;
ALTER TABLE report ADD COLUMN checked_by text;
ALTER TABLE report ADD COLUMN summary jsonb;
ALTER TABLE report ADD CONSTRAINT report_checked_by_somebody CHECK ((checked_at IS NULL) = (checked_by IS NULL));
ALTER TABLE report ADD CONSTRAINT report_summary_sealed CHECK (report_is_sealed(summary));
GRANT UPDATE (checked_at, checked_by, summary) ON report TO surveys_web;

-- Whose report it is, known from the moment it is built: HR reads it before publication, and nobody reads or marks their
-- own. NULL = the address leads to nobody who was under review in this cycle.
CREATE FUNCTION report_person_when_built() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER
    SET search_path = pg_catalog, public, pg_temp AS $$
BEGIN
    IF NEW.reviewee_person IS NULL AND EXISTS (SELECT 1 FROM cycle c WHERE c.id = NEW.cycle_id AND c.report_check) THEN
        SELECT d.person_key INTO NEW.reviewee_person FROM directory d
          JOIN cycle_reviewee_person p ON p.cycle_id = NEW.cycle_id AND p.person_key = d.person_key
         WHERE lower(d.work_email) = lower(NEW.reviewee)
           AND NOT EXISTS (SELECT 1 FROM report x WHERE x.cycle_id = NEW.cycle_id AND x.reviewee_person = d.person_key)
         ORDER BY d.work_email LIMIT 1;
    END IF;
    RETURN NEW;
END $$;
REVOKE ALL ON FUNCTION report_person_when_built() FROM PUBLIC;
CREATE TRIGGER report_person_when_built BEFORE INSERT ON report
    FOR EACH ROW EXECUTE FUNCTION report_person_when_built();

-- The order of the steps. Fires after report_calibrate_release_guard and before the report_release_* triggers (name order).
CREATE FUNCTION report_check_guard() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER
    SET search_path = pg_catalog, public, pg_temp AS $$
DECLARE
    steps boolean;
    cycle_status text;
    rescored boolean := NEW.calibrated IS DISTINCT FROM OLD.calibrated
                        OR NEW.calibration_reason IS DISTINCT FROM OLD.calibration_reason;
    marked boolean := NEW.checked_at IS DISTINCT FROM OLD.checked_at OR NEW.checked_by IS DISTINCT FROM OLD.checked_by;
    written boolean := NEW.summary IS DISTINCT FROM OLD.summary;
    opened boolean := OLD.released_at IS NULL AND NEW.released_at IS NOT NULL;
BEGIN
    IF NOT (rescored OR marked OR written OR opened) THEN
        RETURN NEW;
    END IF;
    SELECT c.report_check, c.status INTO steps, cycle_status FROM cycle c WHERE c.id = NEW.cycle_id;
    IF NOT coalesce(steps, false) THEN
        IF marked OR written THEN
            RAISE EXCEPTION 'the reports of this cycle have no check step';
        END IF;
        RETURN NEW;
    END IF;
    IF opened AND (OLD.checked_at IS NULL OR marked OR written) THEN
        RAISE EXCEPTION 'only a checked report is opened to the person';
    END IF;
    IF rescored AND OLD.released_at IS NULL AND OLD.checked_at IS NOT NULL THEN  -- a changed score is checked again
        NEW.checked_at := NULL;
        NEW.checked_by := NULL;
        marked := true;
    END IF;
    IF NOT (marked OR written) THEN
        RETURN NEW;
    END IF;
    IF OLD.released_at IS NOT NULL OR cycle_status IS DISTINCT FROM 'closed' THEN
        RAISE EXCEPTION 'the person already has this report: its mark and description are final';
    END IF;
    IF written AND OLD.checked_at IS NOT NULL THEN
        RAISE EXCEPTION 'the description changes only before the report is marked as checked';
    END IF;
    IF NEW.checked_at IS NOT NULL AND OLD.checked_at IS NOT NULL THEN
        RAISE EXCEPTION 'this report is already marked as checked';
    END IF;
    IF NEW.checked_at IS NOT NULL
       AND (lower(NEW.checked_by) = lower(NEW.reviewee)
            OR NOT EXISTS (SELECT 1 FROM directory d WHERE lower(d.work_email) = lower(NEW.checked_by)
                              AND d.person_key IS NOT NULL AND d.person_key IS DISTINCT FROM OLD.reviewee_person)) THEN
        RAISE EXCEPTION 'nobody checks the report about themselves';
    END IF;
    IF NEW.checked_at IS NULL THEN  -- back to HR only: no trace of who could open it
        NEW.access_manager := NULL;
        NEW.access_manager_person := NULL;
        NEW.access_manager2 := NULL;
        NEW.access_manager2_person := NULL;
    END IF;
    RETURN NEW;
END $$;
REVOKE ALL ON FUNCTION report_check_guard() FROM PUBLIC;
CREATE TRIGGER report_check_guard BEFORE UPDATE ON report FOR EACH ROW EXECUTE FUNCTION report_check_guard();

-- Who opens it as a manager is written with the mark (0104: the persons fixed at launch) and again when the report is
-- opened to the person; the person stays the one recorded when the report was built.
CREATE FUNCTION report_check_recipients() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER
    SET search_path = pg_catalog, public, pg_temp AS $$
DECLARE
    found record;
BEGIN
    IF NEW.reviewee_person IS NULL THEN
        SELECT d.person_key INTO NEW.reviewee_person FROM directory d
          JOIN cycle_reviewee_person p ON p.cycle_id = NEW.cycle_id AND p.person_key = d.person_key
         WHERE lower(d.work_email) = lower(NEW.reviewee) ORDER BY d.work_email LIMIT 1;
    END IF;
    NEW.reviewee_left := NEW.reviewee_person IS NULL
                         OR NOT EXISTS (SELECT 1 FROM directory d WHERE d.person_key = NEW.reviewee_person);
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
REVOKE ALL ON FUNCTION report_check_recipients() FROM PUBLIC;
CREATE TRIGGER report_check_recipients BEFORE UPDATE OF checked_at, released_at ON report
    FOR EACH ROW WHEN (NEW.checked_at IS NOT NULL
                       AND (OLD.checked_at IS NULL OR (OLD.released_at IS NULL AND NEW.released_at IS NOT NULL)))
    EXECUTE FUNCTION report_check_recipients();

-- The one-step cycles keep the three triggers of 0030, 0046 and 0104 exactly as they were.
DROP TRIGGER report_release_access ON report;
CREATE TRIGGER report_release_access BEFORE UPDATE OF released_at ON report
    FOR EACH ROW WHEN (OLD.released_at IS NULL AND NEW.released_at IS NOT NULL AND NEW.checked_at IS NULL)
    EXECUTE FUNCTION report_release_access();
DROP TRIGGER report_release_person ON report;
CREATE TRIGGER report_release_person BEFORE UPDATE OF released_at ON report
    FOR EACH ROW WHEN (OLD.released_at IS NULL AND NEW.released_at IS NOT NULL AND NEW.checked_at IS NULL)
    EXECUTE FUNCTION report_release_person();
DROP TRIGGER report_release_recipients ON report;
CREATE TRIGGER report_release_recipients BEFORE UPDATE OF released_at ON report
    FOR EACH ROW WHEN (OLD.released_at IS NULL AND NEW.released_at IS NOT NULL AND NEW.checked_at IS NULL)
    EXECUTE FUNCTION report_release_recipients();

-- The heat map, the 9-box, the team average and the cycle's CSV read a `released` cycle: it gets there only when every
-- report is open, so the set of people in them never grows one by one (rule M4).
CREATE FUNCTION cycle_released_all_open() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER
    SET search_path = pg_catalog, public, pg_temp AS $$
BEGIN
    IF NEW.report_check AND EXISTS (SELECT 1 FROM report r WHERE r.cycle_id = NEW.id AND r.released_at IS NULL) THEN
        RAISE EXCEPTION 'some reports of this cycle are not opened yet';
    END IF;
    RETURN NEW;
END $$;
REVOKE ALL ON FUNCTION cycle_released_all_open() FROM PUBLIC;
CREATE TRIGGER cycle_released_all_open BEFORE UPDATE OF status ON cycle
    FOR EACH ROW WHEN (NEW.status = 'released' AND OLD.status IS DISTINCT FROM 'released')
    EXECUTE FUNCTION cycle_released_all_open();

-- 3. Audit actions: a count, never a name or a text.
DO $$
DECLARE
    def text;
    newdef text;
BEGIN
    SELECT pg_get_constraintdef(oid) INTO def FROM pg_constraint
     WHERE conname = 'cycle_audit_action_check' AND conrelid = 'cycle_audit'::regclass;
    newdef := regexp_replace(def, '\]\)\)\)\s*$',
                             ', ''report_check''::text, ''report_uncheck''::text, ''report_text''::text])))');
    IF def IS NULL OR newdef = def THEN
        RAISE EXCEPTION 'cycle_audit_action_check has an unexpected shape: %', def;
    END IF;
    ALTER TABLE cycle_audit DROP CONSTRAINT cycle_audit_action_check;
    EXECUTE 'ALTER TABLE cycle_audit ADD CONSTRAINT cycle_audit_action_check ' || newdef;
END $$;
