-- Migration 0031 (RULES V3). No BEGIN/COMMIT.
-- The V3 archive row can no longer be forged: surveys_web has no INSERT on report_version and no UPDATE on
-- report.version / report.corrected_at. A correction of a released report is now ONE update of calibrated /
-- calibration_reason; the guard trigger (SECURITY DEFINER, so it may write the archive) copies OLD into
-- report_version itself, and sets version = OLD.version + 1 and corrected_at = now() in the database.
REVOKE INSERT ON report_version FROM surveys_web;
REVOKE UPDATE (version, corrected_at) ON report FROM surveys_web;

CREATE OR REPLACE FUNCTION report_calibrate_release_guard() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER
    SET search_path = pg_catalog, public, pg_temp AS $$
DECLARE
    cycle_status text;
    cal_changed boolean := NEW.calibrated IS DISTINCT FROM OLD.calibrated
                           OR NEW.calibration_reason IS DISTINCT FROM OLD.calibration_reason;
    rel_changed boolean := NEW.released_at IS DISTINCT FROM OLD.released_at;
BEGIN
    IF NEW.version IS DISTINCT FROM OLD.version OR NEW.corrected_at IS DISTINCT FROM OLD.corrected_at THEN
        RAISE EXCEPTION 'version and corrected_at are set by the database on a correction (rule V3)';
    END IF;
    IF NEW.payload IS DISTINCT FROM OLD.payload AND OLD.released_at IS NOT NULL THEN
        RAISE EXCEPTION 'a released report is frozen (rule V3)';
    END IF;
    IF NOT (cal_changed OR rel_changed) THEN
        RETURN NEW;
    END IF;
    SELECT status INTO cycle_status FROM cycle WHERE id = NEW.cycle_id;
    IF cycle_status IS DISTINCT FROM 'closed' THEN
        RAISE EXCEPTION 'calibration and release change only while the cycle is closed (rule V)';
    END IF;
    IF OLD.released_at IS NULL THEN
        RETURN NEW;
    END IF;
    -- OLD is released: only a correction, which archives the old version first.
    IF rel_changed THEN
        RAISE EXCEPTION 'a released report is frozen: no revoke, no re-release (rule V3)';
    END IF;
    INSERT INTO report_version (cycle_id, reviewee, version, payload, calibrated, calibration_reason, released_at)
    VALUES (OLD.cycle_id, OLD.reviewee, OLD.version, OLD.payload, OLD.calibrated, OLD.calibration_reason, OLD.released_at);
    NEW.version := OLD.version + 1;
    NEW.corrected_at := now();
    RETURN NEW;
END $$;
