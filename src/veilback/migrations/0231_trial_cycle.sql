-- Migration 0231 (a trial cycle on yourself). No BEGIN/COMMIT (the applier wraps the file). Expand-only.
--
-- A trial is a 360 cycle with `trial_owner`: one real person (the administrator who started it) under review, everybody
-- else made up. A made-up person is an address in the reserved domain `trial.invalid`: participant rows take it in a trial
-- only, the directory never does. A trial is launched with system-held keys only, never as a real cycle, sends no letter,
-- and is erased with everything in it by its owner or after 14 days. Nothing here changes what another cycle accepts.

ALTER TABLE cycle ADD COLUMN trial_owner text;            -- person_key of the only real person; NULL = not a trial
ALTER TABLE cycle ADD COLUMN trial_started timestamptz;
ALTER TABLE cycle ADD CONSTRAINT cycle_trial_dated CHECK ((trial_owner IS NULL) = (trial_started IS NULL));
ALTER TABLE cycle ADD CONSTRAINT cycle_trial_is_test CHECK (trial_owner IS NULL
    OR (kind = '360' AND NOT real_run AND NOT free_text AND NOT ai_paraphrase AND (status = 'draft' OR test_keys)));
CREATE UNIQUE INDEX cycle_one_trial_each ON cycle (trial_owner) WHERE trial_owner IS NOT NULL;
-- view_as.cycle is `SELECT *`, expanded when the view was made: repeat it after adding a column (see 0061).
CREATE OR REPLACE VIEW view_as.cycle AS SELECT * FROM public.cycle;
GRANT SELECT (trial_owner) ON cycle TO surveys_aggregate;   -- the unlock service opens a trial in every run mode

CREATE FUNCTION made_up(p_address text) RETURNS boolean LANGUAGE sql IMMUTABLE
    SET search_path = pg_catalog, public, pg_temp AS $$ SELECT lower(coalesce(p_address, '')) LIKE '%@trial.invalid' $$;

ALTER TABLE directory ADD CONSTRAINT directory_nobody_made_up CHECK (NOT made_up(work_email));

-- No trial is started by default: the web app says so for the one transaction, only with SURVEYS_TRIAL=1.
CREATE FUNCTION cycle_trial_switched_on() RETURNS trigger LANGUAGE plpgsql SET search_path = pg_catalog, public, pg_temp AS $$
BEGIN
    IF current_setting('surveys.trial', true) IS DISTINCT FROM 'on' THEN
        RAISE EXCEPTION 'trial cycles are switched off';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER cycle_trial_switched_on BEFORE INSERT ON cycle FOR EACH ROW
    WHEN (NEW.trial_owner IS NOT NULL) EXECUTE FUNCTION cycle_trial_switched_on();

-- A real cycle never becomes a trial, a trial never a real cycle.
CREATE FUNCTION cycle_trial_fixed() RETURNS trigger LANGUAGE plpgsql SET search_path = pg_catalog, public, pg_temp AS $$
BEGIN
    IF NEW.trial_owner IS DISTINCT FROM OLD.trial_owner OR NEW.trial_started IS DISTINCT FROM OLD.trial_started THEN
        RAISE EXCEPTION 'whether a cycle is a trial is fixed when it is made';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER cycle_trial_fixed BEFORE UPDATE ON cycle FOR EACH ROW EXECUTE FUNCTION cycle_trial_fixed();

CREATE FUNCTION participant_trial_guard() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER
    SET search_path = pg_catalog, public, pg_temp AS $$
DECLARE
    owner text;
    address text;
BEGIN
    SELECT c.trial_owner INTO owner FROM cycle c WHERE c.id = NEW.cycle_id;
    IF owner IS NULL THEN
        IF made_up(NEW.reviewee) OR made_up(NEW.reviewer) THEN
            RAISE EXCEPTION 'a made-up person takes part in a trial cycle only';
        END IF;
        RETURN NEW;
    END IF;
    SELECT lower(d.work_email) INTO address FROM directory d WHERE d.person_key = owner;
    IF lower(NEW.reviewee) IS DISTINCT FROM address
       OR (lower(NEW.reviewer) IS DISTINCT FROM address AND NOT made_up(NEW.reviewer)) THEN
        RAISE EXCEPTION 'a trial cycle holds one real person: the one who started it';
    END IF;
    RETURN NEW;
END $$;
REVOKE ALL ON FUNCTION participant_trial_guard() FROM PUBLIC;
CREATE TRIGGER participant_trial_guard BEFORE INSERT OR UPDATE OF cycle_id, reviewee, reviewer ON participant
    FOR EACH ROW EXECUTE FUNCTION participant_trial_guard();

-- Nobody else is added as an administrator, no report is shared, nobody outside is invited.
CREATE FUNCTION trial_keeps_to_itself() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER
    SET search_path = pg_catalog, public, pg_temp AS $$
DECLARE
    owner text;
BEGIN
    SELECT c.trial_owner INTO owner FROM cycle c WHERE c.id = NEW.cycle_id;
    IF owner IS NULL THEN RETURN NEW; END IF;
    IF TG_TABLE_NAME = 'cycle_admin' THEN
        IF NEW.person_key = owner THEN RETURN NEW; END IF;
    END IF;
    RAISE EXCEPTION 'a trial cycle belongs to the person who started it';
END $$;
REVOKE ALL ON FUNCTION trial_keeps_to_itself() FROM PUBLIC;
CREATE TRIGGER cycle_admin_trial BEFORE INSERT ON cycle_admin FOR EACH ROW EXECUTE FUNCTION trial_keeps_to_itself();
CREATE TRIGGER report_share_trial BEFORE INSERT ON report_share FOR EACH ROW EXECUTE FUNCTION trial_keeps_to_itself();
CREATE TRIGGER external_reviewer_trial BEFORE INSERT ON external_reviewer
    FOR EACH ROW EXECUTE FUNCTION trial_keeps_to_itself();

-- Nobody real is ever fixed as a reader of a trial report, whatever a launch writes: the row is dropped.
-- No letter about a trial, whoever queues it: the row is dropped.
CREATE FUNCTION notify_skips_trial() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER
    SET search_path = pg_catalog, public, pg_temp AS $$
BEGIN
    IF EXISTS (SELECT 1 FROM cycle c WHERE c.id = NEW.cycle_id AND c.trial_owner IS NOT NULL) THEN
        RETURN NULL;
    END IF;
    RETURN NEW;
END $$;
REVOKE ALL ON FUNCTION notify_skips_trial() FROM PUBLIC;
CREATE TRIGGER notify_skips_trial BEFORE INSERT ON notify_outbox FOR EACH ROW EXECUTE FUNCTION notify_skips_trial();
CREATE TRIGGER report_recipient_skips_trial BEFORE INSERT ON report_recipient
    FOR EACH ROW EXECUTE FUNCTION notify_skips_trial();
