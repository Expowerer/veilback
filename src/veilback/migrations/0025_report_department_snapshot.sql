-- Migration 0025 (heatmap snapshot, RULES M4/M8). No BEGIN/COMMIT (the applier wraps the file).
-- The heatmap groups released reports by department. Reading the LIVE directory let a Zoho department move shift one
-- person between rows between two views. The department is copied into the report row at the moment the cycle moves
-- to `released`, and is frozen from then on.
ALTER TABLE report ADD COLUMN department text;
ALTER TABLE report ADD COLUMN department_frozen boolean NOT NULL DEFAULT false;

-- Backfill: cycles that are already `released` get the directory value as of now (the best known value).
UPDATE report r SET department = (SELECT d.department FROM directory d WHERE lower(d.work_email) = lower(r.reviewee)
                                   ORDER BY d.work_email LIMIT 1),
                    department_frozen = true
 WHERE r.cycle_id IN (SELECT id FROM cycle WHERE status = 'released');

CREATE FUNCTION cycle_freeze_report_department() RETURNS trigger LANGUAGE plpgsql
    SET search_path = pg_catalog, public, pg_temp AS $$
BEGIN
    UPDATE report r SET department = (SELECT d.department FROM directory d WHERE lower(d.work_email) = lower(r.reviewee)
                                       ORDER BY d.work_email LIMIT 1),
                        department_frozen = true
     WHERE r.cycle_id = NEW.id AND NOT r.department_frozen;
    RETURN NULL;
END $$;
CREATE TRIGGER cycle_freeze_report_department AFTER UPDATE OF status ON cycle
    FOR EACH ROW WHEN (NEW.status = 'released' AND OLD.status IS DISTINCT FROM 'released')
    EXECUTE FUNCTION cycle_freeze_report_department();

-- Once frozen, the department and the flag never change; before, only the freeze trigger (cycle already `released`)
-- may set them.
CREATE FUNCTION report_department_guard() RETURNS trigger LANGUAGE plpgsql
    SET search_path = pg_catalog, public, pg_temp AS $$
BEGIN
    IF NEW.department IS NOT DISTINCT FROM OLD.department AND NEW.department_frozen = OLD.department_frozen THEN
        RETURN NEW;
    END IF;
    IF OLD.department_frozen THEN
        RAISE EXCEPTION 'the report department is frozen (rule M8)';
    END IF;
    IF (SELECT status FROM cycle WHERE id = NEW.cycle_id) IS DISTINCT FROM 'released' THEN
        RAISE EXCEPTION 'the report department is set only when the cycle is released (rule M8)';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER report_department_guard BEFORE UPDATE ON report
    FOR EACH ROW EXECUTE FUNCTION report_department_guard();
