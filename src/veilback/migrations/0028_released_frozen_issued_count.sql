-- Migration 0028 (released = frozen; RULES V3, V4, V5, G4/J5). No BEGIN/COMMIT.
--
-- 1. Released = frozen. `report` stays the CURRENT version of a person's report (every reader keeps its
--    cycle x reviewee key). Once released_at is set, payload / released_at / calibrated / calibration_reason never change
--    in place. A correction is a new version: the old released version is copied to `report_version` (insert-only,
--    read-only for every role, even the owner), then `report.version` goes up by one and `corrected_at` is stamped. The
--    trigger refuses a correction whose archive row is missing or differs from the row it replaces. No revoke any more.
-- 2. 'correct' joins the cycle_audit actions (V5).
-- 3. published_counts.issued: the aggregate role cannot read `issuance` (anonymity split), so a
--    SECURITY DEFINER function returns ONLY the count of one cycle; the job/abandon write it with the other counts.
ALTER TABLE report ADD COLUMN version integer NOT NULL DEFAULT 1 CHECK (version >= 1);
ALTER TABLE report ADD COLUMN corrected_at timestamptz;

CREATE TABLE report_version (
    cycle_id           uuid NOT NULL,
    reviewee           text NOT NULL,
    version            integer NOT NULL,
    payload            jsonb NOT NULL,
    calibrated         numeric(2, 1),
    calibration_reason text,
    released_at        timestamptz NOT NULL,
    superseded_at      timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (cycle_id, reviewee, version),
    FOREIGN KEY (cycle_id, reviewee) REFERENCES report (cycle_id, reviewee)
);
CREATE FUNCTION report_version_readonly() RETURNS trigger LANGUAGE plpgsql
    SET search_path = pg_catalog, public, pg_temp AS $$
BEGIN
    RAISE EXCEPTION 'a released report version is kept read-only (rule V3)';
END $$;
CREATE TRIGGER report_version_readonly BEFORE UPDATE OR DELETE ON report_version
    FOR EACH ROW EXECUTE FUNCTION report_version_readonly();
CREATE TRIGGER report_version_no_truncate BEFORE TRUNCATE ON report_version
    FOR EACH STATEMENT EXECUTE FUNCTION report_version_readonly();
GRANT SELECT, INSERT ON report_version TO surveys_web;
GRANT UPDATE (version, corrected_at) ON report TO surveys_web;

CREATE OR REPLACE FUNCTION report_calibrate_release_guard() RETURNS trigger LANGUAGE plpgsql
    SET search_path = pg_catalog, public, pg_temp AS $$
DECLARE
    cycle_status text;
    cal_changed boolean := NEW.calibrated IS DISTINCT FROM OLD.calibrated
                           OR NEW.calibration_reason IS DISTINCT FROM OLD.calibration_reason;
    rel_changed boolean := NEW.released_at IS DISTINCT FROM OLD.released_at;
    ver_changed boolean := NEW.version IS DISTINCT FROM OLD.version
                           OR NEW.corrected_at IS DISTINCT FROM OLD.corrected_at;
BEGIN
    IF NEW.payload IS DISTINCT FROM OLD.payload AND OLD.released_at IS NOT NULL THEN
        RAISE EXCEPTION 'a released report is frozen (rule V3)';
    END IF;
    IF NOT (cal_changed OR rel_changed OR ver_changed) THEN
        RETURN NEW;
    END IF;
    SELECT status INTO cycle_status FROM cycle WHERE id = NEW.cycle_id;
    IF cycle_status IS DISTINCT FROM 'closed' THEN
        RAISE EXCEPTION 'calibration and release change only while the cycle is closed (rule V)';
    END IF;
    IF OLD.released_at IS NULL THEN
        IF ver_changed THEN
            RAISE EXCEPTION 'only a released report gets a new version (rule V3)';
        END IF;
        RETURN NEW;
    END IF;
    -- OLD is released: only a correction that archives the old version first.
    IF rel_changed THEN
        RAISE EXCEPTION 'a released report is frozen: no revoke, no re-release (rule V3)';
    END IF;
    IF cal_changed OR ver_changed THEN
        IF NEW.version <> OLD.version + 1 OR NEW.corrected_at IS NULL OR NOT EXISTS (
               SELECT 1 FROM report_version v
                WHERE v.cycle_id = OLD.cycle_id AND v.reviewee = OLD.reviewee AND v.version = OLD.version
                  AND v.payload IS NOT DISTINCT FROM OLD.payload
                  AND v.calibrated IS NOT DISTINCT FROM OLD.calibrated
                  AND v.calibration_reason IS NOT DISTINCT FROM OLD.calibration_reason
                  AND v.released_at = OLD.released_at) THEN
            RAISE EXCEPTION 'a released report changes only as a new version with the old one kept (rule V3)';
        END IF;
    END IF;
    RETURN NEW;
END $$;

ALTER TABLE cycle_audit DROP CONSTRAINT cycle_audit_action_check;
ALTER TABLE cycle_audit ADD CONSTRAINT cycle_audit_action_check CHECK (action IN (
    'abandon', 'participants', 'launch', 'remind',
    'unlock_open', 'unlock_expire', 'unlock_cancel', 'unlock_share', 'unlock_run',
    'calibrate', 'release', 'revoke', 'correct'));

CREATE FUNCTION issued_count(p_cycle uuid) RETURNS integer LANGUAGE sql STABLE SECURITY DEFINER
    SET search_path = pg_catalog, public, pg_temp AS $$
    SELECT count(*)::integer FROM issuance WHERE cycle_id = p_cycle
$$;
REVOKE ALL ON FUNCTION issued_count(uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION issued_count(uuid) TO surveys_aggregate;
