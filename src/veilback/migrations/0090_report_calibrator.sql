-- Migration 0090: who calibrated a report and when. No BEGIN/COMMIT (the applier wraps the file).
--
-- Who last changed the calibration of a report and when (HR's calibration table only; the person never reads these).
-- The web role writes the name; the time is the database's, and neither changes without the calibration itself.
ALTER TABLE report ADD COLUMN calibrated_by text;
ALTER TABLE report ADD COLUMN calibrated_at timestamptz;
GRANT UPDATE (calibrated_by) ON report TO surveys_web;

CREATE FUNCTION report_calibrator_stamp() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF NEW.calibrated IS DISTINCT FROM OLD.calibrated OR NEW.calibration_reason IS DISTINCT FROM OLD.calibration_reason THEN
        NEW.calibrated_at := now();
    ELSE
        NEW.calibrated_by := OLD.calibrated_by;
        NEW.calibrated_at := OLD.calibrated_at;
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER report_calibrator_stamp BEFORE UPDATE ON report
    FOR EACH ROW EXECUTE FUNCTION report_calibrator_stamp();
