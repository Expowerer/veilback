-- Migration 0140 (reminder plan: the middle of the cycle, the day after the deadline, a letter to the admins).
-- No BEGIN/COMMIT (the applier wraps the file).
--
-- 1. What HR chooses in the draft beside `reminder_days` (0092). false = what every cycle did until now, so existing
--    cycles and drafts keep their schedule; the app writes the new default into a new 360 draft.
ALTER TABLE cycle ADD COLUMN reminder_middle boolean NOT NULL DEFAULT false,  -- halfway between start and deadline
                  ADD COLUMN reminder_after  boolean NOT NULL DEFAULT false,  -- the working day after it, if still open
                  ADD COLUMN reminder_admins boolean NOT NULL DEFAULT false;  -- the admins' letter on those days
GRANT SELECT (kind, reminder_middle, reminder_after, reminder_admins) ON cycle TO surveys_notify;

-- 2. The middle comes once: when the deadline moves after it, the new middle is not a second one. No person, no count.
CREATE TABLE reminder_middle_done (
    cycle_id uuid PRIMARY KEY REFERENCES cycle (id) ON DELETE CASCADE,
    slot     text NOT NULL
);
GRANT SELECT, INSERT ON reminder_middle_done TO surveys_notify;

-- 3. At most one reminder letter per person and Kyiv day over ALL cycles. The sender writes the row before it sends, so
--    of two passes at the same moment one gets the key and the other sends nothing. The rows say who was reminded: only
--    the sender reads them, and it removes them the next day.
CREATE TABLE reminder_letter (
    recipient text NOT NULL,
    day       date NOT NULL,
    PRIMARY KEY (recipient, day)
);
GRANT SELECT, INSERT, DELETE ON reminder_letter TO surveys_notify;

-- 4. The admins' letter. Who gets it: the people whose admin right counts today (the rule of the app's get_scopes).
CREATE FUNCTION cycle_admin_recipients() RETURNS TABLE (email text) LANGUAGE sql STABLE SECURITY DEFINER
    SET search_path = pg_catalog, public, pg_temp AS $$
    SELECT DISTINCT lower(d.work_email) FROM directory_grant g JOIN directory d ON d.person_key = g.person_key
     WHERE g.scope = 'surveys_admin' AND d.work_email IS NOT NULL
$$;

-- What it says about a cycle: one of two wide ranges of sent forms. Written by 0180, which stores it once a day.
CREATE FUNCTION reminder_fill_range(p_cycle uuid) RETURNS text LANGUAGE sql STABLE SECURITY DEFINER
    SET search_path = pg_catalog, public, pg_temp AS $$ SELECT 'none'::text $$;
REVOKE ALL ON FUNCTION cycle_admin_recipients(), reminder_fill_range(uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION cycle_admin_recipients(), reminder_fill_range(uuid) TO surveys_notify;

DO $$
DECLARE
    def text;
    newdef text;
BEGIN
    SELECT pg_get_constraintdef(oid) INTO def FROM pg_constraint
     WHERE conname = 'notify_outbox_kind_check' AND conrelid = 'notify_outbox'::regclass;
    newdef := regexp_replace(def, '\]\)\)\)\s*$', ', ''reminder_admin''::text])))');
    IF def IS NULL OR newdef = def THEN
        RAISE EXCEPTION 'notify_outbox_kind_check has an unexpected shape: %', def;
    END IF;
    ALTER TABLE notify_outbox DROP CONSTRAINT notify_outbox_kind_check;
    EXECUTE 'ALTER TABLE notify_outbox ADD CONSTRAINT notify_outbox_kind_check ' || newdef;
END $$;

-- view_as.cycle is `SELECT *`, expanded when the view was made: repeat it after adding a column (see 0061).
CREATE OR REPLACE VIEW view_as.cycle AS SELECT * FROM public.cycle;
