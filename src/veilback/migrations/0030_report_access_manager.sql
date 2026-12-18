-- Migration 0030 (RULES R2 which manager, E-L leaver). No BEGIN/COMMIT (the applier wraps the file).
--
-- Rating groups stay frozen at launch (participant rows, A3). Report ACCESS is a separate fact decided when a report is
-- released: `report.access_manager` = the reviewee's manager in the directory copy at that moment, unless `surveys_hr`
-- set an override before release (`report_access_override`, audited as 'access_override'). A reviewee who is not in the
-- directory copy at release has left: `reviewee_left` = true, no manager access, HR only (E-L).
ALTER TABLE report ADD COLUMN access_manager text;
ALTER TABLE report ADD COLUMN reviewee_left boolean NOT NULL DEFAULT false;

CREATE TABLE report_access_override (
    cycle_id      uuid NOT NULL REFERENCES cycle (id),
    reviewee      text NOT NULL,
    manager_email text NOT NULL CHECK (manager_email = lower(manager_email) AND position('@' IN manager_email) > 1),
    set_by        text NOT NULL,
    set_at        timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (cycle_id, reviewee)
);
GRANT SELECT, INSERT, UPDATE ON report_access_override TO surveys_web;

-- An override is allowed only while the report is not released yet.
CREATE FUNCTION report_access_override_guard() RETURNS trigger LANGUAGE plpgsql
    SET search_path = pg_catalog, public, pg_temp AS $$
BEGIN
    IF EXISTS (SELECT 1 FROM report r WHERE r.cycle_id = NEW.cycle_id AND lower(r.reviewee) = lower(NEW.reviewee)
                  AND r.released_at IS NOT NULL) THEN
        RAISE EXCEPTION 'the report is already released: its manager access is fixed (rule R2)';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER report_access_override_guard BEFORE INSERT OR UPDATE ON report_access_override
    FOR EACH ROW EXECUTE FUNCTION report_access_override_guard();

-- At release: copy the manager (override first, else the directory) and the leaver flag into the report row.
CREATE FUNCTION report_release_access() RETURNS trigger LANGUAGE plpgsql
    SET search_path = pg_catalog, public, pg_temp AS $$
BEGIN
    NEW.reviewee_left := NOT EXISTS (SELECT 1 FROM directory d WHERE lower(d.work_email) = lower(NEW.reviewee));
    IF NEW.reviewee_left THEN
        NEW.access_manager := NULL;
    ELSE
        NEW.access_manager := COALESCE(
            (SELECT o.manager_email FROM report_access_override o
              WHERE o.cycle_id = NEW.cycle_id AND lower(o.reviewee) = lower(NEW.reviewee)),
            (SELECT lower(d.manager_email) FROM directory d WHERE lower(d.work_email) = lower(NEW.reviewee)
              ORDER BY d.work_email LIMIT 1));
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER report_release_access BEFORE UPDATE OF released_at ON report
    FOR EACH ROW WHEN (OLD.released_at IS NULL AND NEW.released_at IS NOT NULL)
    EXECUTE FUNCTION report_release_access();

-- Backfill: reports released before this migration take the directory value as of now (best known value).
UPDATE report r SET reviewee_left = NOT EXISTS (SELECT 1 FROM directory d WHERE lower(d.work_email) = lower(r.reviewee)),
                    access_manager = (SELECT lower(d.manager_email) FROM directory d
                                       WHERE lower(d.work_email) = lower(r.reviewee) ORDER BY d.work_email LIMIT 1)
 WHERE r.released_at IS NOT NULL;

-- 'access_override' joins the cycle_audit actions (V5). Same list as 0028 plus the new action.
ALTER TABLE cycle_audit DROP CONSTRAINT cycle_audit_action_check;
ALTER TABLE cycle_audit ADD CONSTRAINT cycle_audit_action_check CHECK (action IN (
    'abandon', 'participants', 'launch', 'remind',
    'unlock_open', 'unlock_expire', 'unlock_cancel', 'unlock_share', 'unlock_run',
    'calibrate', 'release', 'revoke', 'correct', 'access_override'));
