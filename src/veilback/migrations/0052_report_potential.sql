-- Migration 0052 (9-box potential, set by HR for a fully released cycle). No BEGIN/COMMIT (the applier wraps the file).
--
-- `report_potential`: one potential (low / mid / high) per released report, keyed by cycle + PERSON KEY (no address).
-- It hangs off the report by a composite foreign key with ON DELETE CASCADE, so the retention purge that deletes the
-- report (0047) removes the potential with it; the purge job needs no change. Who can read it: the web role, and the
-- screen shows names to `surveys_hr` only (counts to `surveys_exec`). Lives as long as the report (retention class `reports`).
-- Written by `surveys_web` only while the cycle is `released` and the report is released (trigger below). Every set,
-- change or clear is one `cycle_audit` row of the action `potential` (the app writes it in the same transaction).

-- The foreign key target must be unique. reviewee_person is NULL until release (NULLs do not clash); one person is one
-- directory row (directory_person_key_uniq), so a cycle cannot hold two released reports of one person key.
ALTER TABLE report ADD CONSTRAINT report_cycle_person_uniq UNIQUE (cycle_id, reviewee_person);

CREATE TABLE report_potential (
    cycle_id   uuid        NOT NULL,
    person_key text        NOT NULL,
    potential  text        NOT NULL CHECK (potential IN ('low', 'mid', 'high')),
    set_at     timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (cycle_id, person_key),
    FOREIGN KEY (cycle_id, person_key) REFERENCES report (cycle_id, reviewee_person) ON DELETE CASCADE
);
GRANT SELECT, INSERT, UPDATE, DELETE ON report_potential TO surveys_web;

CREATE FUNCTION report_potential_guard() RETURNS trigger LANGUAGE plpgsql
    SET search_path = pg_catalog, public, pg_temp AS $$
BEGIN
    IF TG_OP = 'DELETE' THEN
        IF NOT EXISTS (SELECT 1 FROM cycle WHERE id = OLD.cycle_id AND status = 'released') THEN
            RAISE EXCEPTION 'potential can only be changed in a fully released cycle';
        END IF;
        RETURN OLD;
    END IF;
    IF NOT EXISTS (SELECT 1 FROM cycle c JOIN report r ON r.cycle_id = c.id
                    WHERE c.id = NEW.cycle_id AND c.status = 'released' AND r.reviewee_person = NEW.person_key
                      AND r.released_at IS NOT NULL AND NOT r.reviewee_left) THEN
        RAISE EXCEPTION 'potential can only be set in a fully released cycle, for a released report';
    END IF;
    NEW.set_at := now();
    RETURN NEW;
END $$;
-- Not on a cascade delete from the report (the purge removes released cycles' rows): only a direct delete is guarded.
CREATE TRIGGER report_potential_guard BEFORE INSERT OR UPDATE ON report_potential
    FOR EACH ROW EXECUTE FUNCTION report_potential_guard();
CREATE TRIGGER report_potential_guard_delete BEFORE DELETE ON report_potential
    FOR EACH ROW WHEN (pg_trigger_depth() = 0) EXECUTE FUNCTION report_potential_guard();

-- The audit action 'potential'; the list is read from the live constraint and extended, like 0041.
DO $$
DECLARE
    def text;
    newdef text;
BEGIN
    SELECT pg_get_constraintdef(oid) INTO def FROM pg_constraint
     WHERE conname = 'cycle_audit_action_check' AND conrelid = 'cycle_audit'::regclass;
    newdef := regexp_replace(def, '\]\)\)\)\s*$', ', ''potential''::text])))');
    IF def IS NULL OR newdef = def THEN
        RAISE EXCEPTION 'cycle_audit_action_check has an unexpected shape: %', def;
    END IF;
    ALTER TABLE cycle_audit DROP CONSTRAINT cycle_audit_action_check;
    EXECUTE 'ALTER TABLE cycle_audit ADD CONSTRAINT cycle_audit_action_check ' || newdef;
END $$;
