-- Migration 0098 (the employee sees a rejected proposal; a re-issued form is announced to its owner). No BEGIN/COMMIT.

-- 1. A colleague proposed by the reviewee and removed by somebody else. `by_role` says no more than the screen does; no
--    reason, no name, no time. Written by the web role in the statement that removes the nomination.
CREATE TABLE peer_rejection (
    cycle_id uuid NOT NULL REFERENCES cycle (id) ON DELETE CASCADE,
    reviewee text NOT NULL,
    reviewer text NOT NULL,
    by_role  text NOT NULL CHECK (by_role IN ('manager', 'approver', 'hr')),
    PRIMARY KEY (cycle_id, reviewee, reviewer)
);
GRANT SELECT, INSERT, UPDATE, DELETE ON peer_rejection TO surveys_web;

-- It goes with the person's own participant row (draft cleanup, cycle delete, retention).
CREATE FUNCTION peer_rejection_forget() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER
    SET search_path = pg_catalog, public, pg_temp AS $$
BEGIN
    DELETE FROM peer_rejection WHERE cycle_id = OLD.cycle_id AND reviewee = lower(OLD.reviewee);
    RETURN NULL;
END $$;
CREATE TRIGGER peer_rejection_forget AFTER DELETE ON participant
    FOR EACH ROW WHEN (OLD.role = 'self') EXECUTE FUNCTION peer_rejection_forget();

-- 2. A re-issue (L5) queues a mail to the person alone. surveys_web has no privilege here: HR's screen and pages cannot
--    tell whether a row was written. The rows are filled by triggers on the two re-issue markers.
CREATE TABLE notify_reopened (
    id         bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    cycle_id   uuid NOT NULL REFERENCES cycle (id) ON DELETE CASCADE,
    recipient  text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now()
);
GRANT SELECT, DELETE ON notify_reopened TO surveys_notify;

-- An outside reviewer has no home page and gets only the two guest mails.
CREATE FUNCTION notify_reopened_form() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER
    SET search_path = pg_catalog, public, pg_temp AS $$
BEGIN
    INSERT INTO notify_reopened (cycle_id, recipient)
    SELECT NEW.cycle_id, lower(NEW.reviewer)
     WHERE NOT EXISTS (SELECT 1 FROM external_reviewer e
                        WHERE e.cycle_id = NEW.cycle_id AND e.email = lower(NEW.reviewer));
    RETURN NULL;
END $$;
CREATE TRIGGER notify_reopened_form AFTER INSERT ON ballot_reissue
    FOR EACH ROW EXECUTE FUNCTION notify_reopened_form();

CREATE FUNCTION notify_reopened_wave() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER
    SET search_path = pg_catalog, public, pg_temp AS $$
BEGIN
    INSERT INTO notify_reopened (cycle_id, recipient)
    SELECT NEW.cycle_id, lower(d.work_email) FROM directory d
     WHERE d.person_key = NEW.person_key AND d.work_email IS NOT NULL LIMIT 1;
    RETURN NULL;
END $$;
CREATE TRIGGER notify_reopened_wave AFTER INSERT ON pulse_reissue
    FOR EACH ROW EXECUTE FUNCTION notify_reopened_wave();

-- Nothing that names who was re-issued outlives the launched cycle, whether or not a sender runs.
CREATE FUNCTION notify_reopened_forget() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER
    SET search_path = pg_catalog, public, pg_temp AS $$
BEGIN
    DELETE FROM notify_reopened WHERE cycle_id = NEW.id;
    DELETE FROM notify_outbox WHERE cycle_id = NEW.id AND kind = 'reopened';
    RETURN NULL;
END $$;
CREATE TRIGGER notify_reopened_forget AFTER UPDATE OF status ON cycle
    FOR EACH ROW WHEN (OLD.status = 'launched' AND NEW.status <> 'launched') EXECUTE FUNCTION notify_reopened_forget();

-- The waves whose ballot this person got back, for their own home page.
CREATE FUNCTION pulse_reopened_waves(p_email text) RETURNS TABLE (cycle_id uuid) LANGUAGE sql STABLE SECURITY DEFINER
    SET search_path = pg_catalog, public, pg_temp AS $$
    SELECT r.cycle_id FROM pulse_reissue r JOIN directory d ON d.person_key = r.person_key
      JOIN cycle c ON c.id = r.cycle_id
     WHERE c.status = 'launched' AND lower(d.work_email) = lower(p_email)
$$;
REVOKE ALL ON FUNCTION pulse_reopened_waves(text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION pulse_reopened_waves(text) TO surveys_web;

DO $$
DECLARE
    def text;
    newdef text;
BEGIN
    SELECT pg_get_constraintdef(oid) INTO def FROM pg_constraint
     WHERE conname = 'notify_outbox_kind_check' AND conrelid = 'notify_outbox'::regclass;
    newdef := regexp_replace(def, '\]\)\)\)\s*$', ', ''reopened''::text])))');
    IF def IS NULL OR newdef = def THEN
        RAISE EXCEPTION 'notify_outbox_kind_check has an unexpected shape: %', def;
    END IF;
    ALTER TABLE notify_outbox DROP CONSTRAINT notify_outbox_kind_check;
    EXECUTE 'ALTER TABLE notify_outbox ADD CONSTRAINT notify_outbox_kind_check ' || newdef;
END $$;
