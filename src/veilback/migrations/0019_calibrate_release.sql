-- Migration 0019 (calibrate-release, RULES V). No BEGIN/COMMIT (the applier wraps the file).
-- Calibration lives on the report row (surveys_web already has UPDATE on report). The database, not only the app,
-- keeps the V rules: calibration, release and revoke change only while the cycle is `closed`, a released report is
-- not calibrated, and a report the person acknowledged is not revoked. `acknowledged_at` changes are untouched here.
ALTER TABLE report ADD COLUMN calibrated numeric(2, 1) CHECK (calibrated IS NULL OR calibrated BETWEEN 1 AND 5);
ALTER TABLE report ADD COLUMN calibration_reason text CHECK (calibration_reason IS NULL OR length(calibration_reason) <= 200);
ALTER TABLE report ADD CONSTRAINT report_calibration_has_reason
    CHECK (calibrated IS NULL OR length(btrim(coalesce(calibration_reason, ''))) > 0);

CREATE FUNCTION report_calibrate_release_guard() RETURNS trigger LANGUAGE plpgsql
    SET search_path = pg_catalog, public, pg_temp AS $$
DECLARE
    cycle_status text;
    cal_changed boolean := NEW.calibrated IS DISTINCT FROM OLD.calibrated
                           OR NEW.calibration_reason IS DISTINCT FROM OLD.calibration_reason;
    rel_changed boolean := NEW.released_at IS DISTINCT FROM OLD.released_at;
BEGIN
    IF NOT (cal_changed OR rel_changed) THEN
        RETURN NEW;
    END IF;
    SELECT status INTO cycle_status FROM cycle WHERE id = NEW.cycle_id;
    IF cycle_status IS DISTINCT FROM 'closed' THEN
        RAISE EXCEPTION 'calibration and release change only while the cycle is closed (rule V)';
    END IF;
    IF cal_changed AND OLD.released_at IS NOT NULL THEN
        RAISE EXCEPTION 'a released report is not calibrated (rule V)';
    END IF;
    IF rel_changed AND NEW.released_at IS NULL AND OLD.acknowledged_at IS NOT NULL THEN
        RAISE EXCEPTION 'an acknowledged report is not revoked (rule V)';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER report_calibrate_release_guard BEFORE UPDATE ON report
    FOR EACH ROW EXECUTE FUNCTION report_calibrate_release_guard();
