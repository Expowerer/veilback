-- Migration 0296 (the reminder to the direct manager after a low score; setting `low_reminder`, 0295). No BEGIN/COMMIT (the
-- applier wraps the file).
--
-- The mail job cannot read a report. So the opening (web) notes which opened reports show an average below 3.0, computed
-- from the figures the page shows: a hidden figure counts for nothing. The web role cannot read the note back, so no page
-- and no list can show it; the mail job reads only which managers still have a step to take.
CREATE TABLE report_followup (
    cycle_id uuid NOT NULL,
    reviewee text NOT NULL,
    PRIMARY KEY (cycle_id, reviewee),
    FOREIGN KEY (cycle_id, reviewee) REFERENCES report (cycle_id, reviewee) ON DELETE CASCADE
);
-- How many reminders a manager got about a cycle, and the day of the last one.
CREATE TABLE report_followup_notice (
    cycle_id   uuid NOT NULL REFERENCES cycle (id) ON DELETE CASCADE,
    person_key text NOT NULL,
    sent       integer NOT NULL,
    last_on    date NOT NULL,
    PRIMARY KEY (cycle_id, person_key)
);
GRANT SELECT (cycle_id) ON report_followup TO surveys_notify;
GRANT SELECT, INSERT, UPDATE, DELETE ON report_followup_notice TO surveys_notify;

CREATE FUNCTION report_followup_note(p_cycle uuid, p_reviewee text) RETURNS void
LANGUAGE sql SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp AS $$
    INSERT INTO report_followup (cycle_id, reviewee)
    SELECT r.cycle_id, r.reviewee FROM report r JOIN cycle c ON c.id = r.cycle_id AND c.owner_rules AND c.low_reminder
     WHERE r.cycle_id = p_cycle AND r.reviewee = p_reviewee AND r.released_at IS NOT NULL
    ON CONFLICT DO NOTHING
$$;
REVOKE ALL ON FUNCTION report_followup_note(uuid, text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION report_followup_note(uuid, text) TO surveys_web;

-- The direct managers (the holders of the 1-2-1, 0205) with something left to do on a noted report: the person has not
-- confirmed the 1-2-1, or the cycle has recommendations and none were saved. `since` = the opening of the oldest such
-- report. Nothing while access to the reports of a cycle is closed (0270; the archive alone stops nothing).
CREATE FUNCTION report_followup_waiting()
    RETURNS TABLE (cycle_id uuid, person_key text, email text, since timestamptz)
    LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp AS $$
    SELECT r.cycle_id, m.person_key, lower(m.work_email), min(r.released_at)
      FROM report_followup f
      JOIN report r ON r.cycle_id = f.cycle_id AND r.reviewee = f.reviewee
      JOIN cycle c ON c.id = r.cycle_id AND c.owner_rules AND c.low_reminder AND c.report_check
       AND c.status IN ('closed', 'released') AND c.access_closed_at IS NULL
      JOIN directory m ON m.person_key IN (r.access_manager_person, r.access_manager2_person)
      LEFT JOIN one_to_one o ON o.cycle_id = r.cycle_id AND o.reviewee = r.reviewee
      LEFT JOIN report_recommendation t ON t.cycle_id = r.cycle_id AND t.reviewee = r.reviewee
     WHERE r.released_at IS NOT NULL AND NOT r.reviewee_left
       AND one_to_one_leader(c.owner_rules, m.person_key, r.access_manager_person, r.access_manager2_person)
       AND NOT EXISTS (SELECT 1 FROM manual_person h WHERE h.person_key = m.person_key AND h.joined_at IS NULL)
       AND EXISTS (SELECT 1 FROM directory d WHERE d.person_key = r.reviewee_person)
       AND (o.confirmed_at IS NULL OR (c.tips_in_report AND t.published_at IS NULL))
     GROUP BY r.cycle_id, m.person_key, lower(m.work_email)
$$;
REVOKE ALL ON FUNCTION report_followup_waiting() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION report_followup_waiting() TO surveys_notify;

DO $$
DECLARE
    def text;
    newdef text;
BEGIN
    SELECT pg_get_constraintdef(oid) INTO def FROM pg_constraint
     WHERE conname = 'notify_outbox_kind_check' AND conrelid = 'notify_outbox'::regclass;
    newdef := regexp_replace(def, '\]\)\)\)\s*$', ', ''follow_up''::text])))');
    IF def IS NULL OR newdef = def THEN
        RAISE EXCEPTION 'notify_outbox_kind_check has an unexpected shape: %', def;
    END IF;
    ALTER TABLE notify_outbox DROP CONSTRAINT notify_outbox_kind_check;
    EXECUTE 'ALTER TABLE notify_outbox ADD CONSTRAINT notify_outbox_kind_check ' || newdef;
END $$;

-- A report opened while acting (0216) sends no reminder either (0218).
CREATE TRIGGER acted_mail_followup AFTER UPDATE OF released_at ON report FOR EACH ROW
    WHEN (coalesce(current_setting('surveys.act_as', true), '') <> '' AND NEW.released_at IS NOT NULL
          AND OLD.released_at IS NULL)
    EXECUTE FUNCTION acted_mail_mark('follow_up');
