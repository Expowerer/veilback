-- surveys database, migration 0079 (security fixes of 0.1.6). No BEGIN/COMMIT (the applier wraps the file).
-- 1. Report sharing (0072) never applies to answers collected before respondents were told about it: `share_announced`
--    is false for every cycle that is past draft when this runs, true for drafts and new cycles, locked at launch.

ALTER TABLE cycle ADD COLUMN share_announced boolean NOT NULL DEFAULT false;
ALTER TABLE cycle ALTER COLUMN share_announced SET DEFAULT true;
UPDATE cycle SET share_announced = true WHERE status = 'draft';

-- The 0064 definition plus the new column.
CREATE OR REPLACE FUNCTION cycle_lock_settings() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF OLD.status <> 'draft'
       AND (NEW.manager_report_view IS DISTINCT FROM OLD.manager_report_view
            OR NEW.hr_sees_comments IS DISTINCT FROM OLD.hr_sees_comments
            OR NEW.ai_paraphrase IS DISTINCT FROM OLD.ai_paraphrase
            OR NEW.free_text IS DISTINCT FROM OLD.free_text
            OR NEW.reviewer_mode IS DISTINCT FROM OLD.reviewer_mode
            OR NEW.report_access_level IS DISTINCT FROM OLD.report_access_level
            OR NEW.cycle_type IS DISTINCT FROM OLD.cycle_type
            OR NEW.peer_approver IS DISTINCT FROM OLD.peer_approver
            OR NEW.share_announced IS DISTINCT FROM OLD.share_announced) THEN
        RAISE EXCEPTION 'cycle settings are locked once the cycle has launched (rule R4)';
    END IF;
    RETURN NEW;
END $$;

-- The view-as view is re-expanded over the new column.
CREATE OR REPLACE VIEW view_as.cycle AS SELECT * FROM public.cycle;

-- The two 0072 definitions with the flag added; owner and grants stay.
CREATE OR REPLACE VIEW report_share_live AS
    SELECT s.id, s.cycle_id, s.reviewee, s.recipient_person, s.shared_by_person, s.relation, s.created_at, s.expires_at
      FROM report_share s
      JOIN report r ON r.cycle_id = s.cycle_id AND r.reviewee = s.reviewee
      JOIN cycle c ON c.id = r.cycle_id
     WHERE s.withdrawn_at IS NULL AND s.expires_at > now()
       AND r.released_at IS NOT NULL AND c.status IN ('closed', 'released') AND c.kind = '360'
       AND c.report_access_level IN ('share', 'full') AND c.share_announced AND NOT r.reviewee_left
       AND EXISTS (SELECT 1 FROM directory d WHERE d.person_key = r.reviewee_person)
       AND EXISTS (SELECT 1 FROM directory d WHERE d.person_key = s.recipient_person);
CREATE OR REPLACE FUNCTION report_share_relation(p_actor text, p_cycle uuid, p_reviewee text) RETURNS text
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp AS $$
    SELECT CASE WHEN me.person_key = r.reviewee_person THEN 'reviewee'
                WHEN me.person_key = r.access_manager_person THEN 'manager' END
      FROM report r JOIN cycle c ON c.id = r.cycle_id
      JOIN directory me ON lower(me.work_email) = lower(p_actor)
     WHERE r.cycle_id = p_cycle AND lower(r.reviewee) = lower(p_reviewee)
       AND r.released_at IS NOT NULL AND c.status IN ('closed', 'released') AND c.kind = '360'
       AND c.report_access_level IN ('share', 'full') AND c.share_announced AND NOT r.reviewee_left
       AND EXISTS (SELECT 1 FROM directory d WHERE d.person_key = r.reviewee_person)
     LIMIT 1
$$;

-- 2. A guest's row must not time their ballot (0069). Consent keeps the day only. The code times are removed when the
--    code is used (or the invitation withdrawn) and when the cycle leaves 'launched', with the code mail rows, which
--    carry the same times next to the same address.
--    The 30-codes total, 5 tries and 10 minutes are untouched. The hourly window (5 codes) must not restart on a sign-in,
--    so its start is not removed but rounded UP to a full hour: it then lasts 1-2 hours, never less. The one-minute gap
--    between two codes ends with a sign-in (only the mailbox owner can do that; the hourly limit still holds).
ALTER TABLE external_reviewer ALTER COLUMN consent_at TYPE date USING (consent_at AT TIME ZONE 'UTC')::date;

CREATE FUNCTION external_reviewer_code_used() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER
    SET search_path = pg_catalog, public, pg_temp AS $$
BEGIN
    NEW.code_sent_at := NULL;
    NEW.code_expires_at := NULL;
    NEW.code_window_at := date_trunc('hour', NEW.code_window_at + interval '1 hour' - interval '1 microsecond');
    DELETE FROM notify_outbox WHERE cycle_id = NEW.cycle_id AND recipient = NEW.email AND kind = 'guest_code';
    RETURN NEW;
END $$;
REVOKE ALL ON FUNCTION external_reviewer_code_used() FROM PUBLIC;
CREATE TRIGGER external_reviewer_code_used BEFORE UPDATE OF code_hash ON external_reviewer
    FOR EACH ROW WHEN (OLD.code_hash IS NOT NULL AND NEW.code_hash IS NULL)
    EXECUTE FUNCTION external_reviewer_code_used();

CREATE FUNCTION cycle_forget_guest_code_times() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER
    SET search_path = pg_catalog, public, pg_temp AS $$
BEGIN
    -- two statements: the first may fire the trigger above, which rounds the window start the second one removes
    UPDATE external_reviewer SET code_hash = NULL, code_sent_at = NULL, code_expires_at = NULL WHERE cycle_id = NEW.id;
    UPDATE external_reviewer SET code_window_at = NULL, code_window_count = 0 WHERE cycle_id = NEW.id;
    DELETE FROM notify_outbox WHERE cycle_id = NEW.id AND kind = 'guest_code';
    RETURN NULL;
END $$;
REVOKE ALL ON FUNCTION cycle_forget_guest_code_times() FROM PUBLIC;
CREATE TRIGGER cycle_forget_guest_code_times AFTER UPDATE OF status ON cycle
    FOR EACH ROW WHEN (OLD.status = 'launched' AND NEW.status <> 'launched')
    EXECUTE FUNCTION cycle_forget_guest_code_times();

-- Rows written before this migration.
UPDATE external_reviewer e SET code_hash = NULL, code_sent_at = NULL, code_expires_at = NULL,
       code_window_at = NULL, code_window_count = 0
  FROM cycle c WHERE c.id = e.cycle_id AND c.status NOT IN ('draft', 'launched');
UPDATE external_reviewer SET code_sent_at = NULL, code_expires_at = NULL,
       code_window_at = date_trunc('hour', code_window_at + interval '1 hour' - interval '1 microsecond')
 WHERE code_hash IS NULL;
DELETE FROM notify_outbox n USING external_reviewer e
 WHERE n.cycle_id = e.cycle_id AND n.recipient = e.email AND n.kind = 'guest_code' AND e.code_hash IS NULL;

-- 3. The person a report is about also sees the accesses that have ended or were withdrawn, so a short share by the
--    manager leaves a trace. Through a function: the web role still reads no share table, and only the reviewee gets rows.
CREATE FUNCTION report_share_ended(p_actor text, p_cycle uuid, p_reviewee text)
RETURNS TABLE (recipient_name text, relation text, created_at timestamptz, ended_at timestamptz, withdrawn boolean)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp AS $$
    SELECT COALESCE(d.display_name, d.work_email), s.relation, s.created_at,
           COALESCE(s.withdrawn_at, CASE WHEN s.expires_at <= now() THEN s.expires_at END), s.withdrawn_at IS NOT NULL
      FROM report_share s
      JOIN report r ON r.cycle_id = s.cycle_id AND r.reviewee = s.reviewee
      JOIN directory me ON lower(me.work_email) = lower(p_actor) AND me.person_key = r.reviewee_person
      LEFT JOIN directory d ON d.person_key = s.recipient_person
     WHERE s.cycle_id = p_cycle AND lower(s.reviewee) = lower(p_reviewee)
       AND NOT EXISTS (SELECT 1 FROM report_share_live l WHERE l.id = s.id)
     ORDER BY s.created_at, s.id
$$;
REVOKE ALL ON FUNCTION report_share_ended(text, uuid, text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION report_share_ended(text, uuid, text) TO surveys_web;

-- 4. Retention, class `audit`: the change journal and the cancel requests of 0076 (both name who did it).
GRANT SELECT (cycle_id, at), DELETE ON cycle_change TO surveys_retention;
GRANT SELECT (cycle_id, at), DELETE ON cycle_cancel_request TO surveys_retention;
