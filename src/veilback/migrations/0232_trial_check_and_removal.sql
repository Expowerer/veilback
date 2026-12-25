-- Migration 0232 (the trial cycle: the check of its report, and its removal). No BEGIN/COMMIT (the applier wraps the file).
--
-- 1. The rule of 0120 «nobody checks the report about themselves» stays for every cycle but a trial (0231), where every
--    other role is filled by the system. The function is the one of 0193 (the latest) with that one condition.
CREATE OR REPLACE FUNCTION report_check_guard() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER
    SET search_path = pg_catalog, public, pg_temp AS $$
DECLARE
    steps boolean;
    owner boolean;
    cycle_status text;
    rescored boolean := NEW.calibrated IS DISTINCT FROM OLD.calibrated
                        OR NEW.calibration_reason IS DISTINCT FROM OLD.calibration_reason;
    marked boolean := NEW.checked_at IS DISTINCT FROM OLD.checked_at OR NEW.checked_by IS DISTINCT FROM OLD.checked_by;
    written boolean := NEW.summary IS DISTINCT FROM OLD.summary;
    opened boolean := OLD.released_at IS NULL AND NEW.released_at IS NOT NULL;
BEGIN
    IF NOT (rescored OR marked OR written OR opened) THEN
        RETURN NEW;
    END IF;
    SELECT c.report_check, c.owner_rules, c.status INTO steps, owner, cycle_status FROM cycle c WHERE c.id = NEW.cycle_id;
    IF NOT coalesce(steps, false) THEN
        IF marked OR written THEN
            RAISE EXCEPTION 'the reports of this cycle have no check step';
        END IF;
        RETURN NEW;
    END IF;
    IF owner AND (rescored OR (written AND NEW.summary IS NOT NULL)) THEN
        RAISE EXCEPTION 'nobody changes a score or writes into a report of this cycle';
    END IF;
    IF opened AND (OLD.checked_at IS NULL OR marked OR written) THEN
        RAISE EXCEPTION 'only a checked report is opened to the person';
    END IF;
    IF rescored AND OLD.released_at IS NULL AND OLD.checked_at IS NOT NULL THEN  -- a changed score is checked again
        NEW.checked_at := NULL;
        NEW.checked_by := NULL;
        marked := true;
    END IF;
    IF NOT (marked OR written) THEN
        RETURN NEW;
    END IF;
    IF OLD.released_at IS NOT NULL OR cycle_status IS DISTINCT FROM 'closed' THEN
        RAISE EXCEPTION 'the person already has this report: its mark and description are final';
    END IF;
    IF written AND OLD.checked_at IS NOT NULL THEN
        RAISE EXCEPTION 'the description changes only before the report is marked as checked';
    END IF;
    IF NEW.checked_at IS NOT NULL AND OLD.checked_at IS NOT NULL THEN
        RAISE EXCEPTION 'this report is already marked as checked';
    END IF;
    IF NEW.checked_at IS NOT NULL
       -- a trial (0231): its owner stands in for HR about their own made-up report
       AND NOT EXISTS (SELECT 1 FROM cycle c WHERE c.id = NEW.cycle_id AND c.trial_owner IS NOT NULL)
       AND (lower(NEW.checked_by) = lower(NEW.reviewee)
            OR NOT EXISTS (SELECT 1 FROM directory d WHERE lower(d.work_email) = lower(NEW.checked_by)
                              AND d.person_key IS NOT NULL AND d.person_key IS DISTINCT FROM OLD.reviewee_person)) THEN
        RAISE EXCEPTION 'nobody checks the report about themselves';
    END IF;
    IF NEW.checked_at IS NULL THEN  -- back to HR only: no trace of who could open it
        NEW.access_manager := NULL;
        NEW.access_manager_person := NULL;
        NEW.access_manager2 := NULL;
        NEW.access_manager2_person := NULL;
    END IF;
    RETURN NEW;
END $$;

-- 2. A launched trial goes through the same ticket as a finished cycle (0142), whatever its state; nothing else changes.
CREATE OR REPLACE FUNCTION cycle_delete_guard() RETURNS trigger LANGUAGE plpgsql
    SET search_path = pg_catalog, public, pg_temp AS $$
BEGIN
    IF NOT cycle_delete_open(OLD.id)
       OR (OLD.trial_owner IS NULL AND (OLD.archived_at IS NULL OR OLD.status NOT IN ('released', 'abandoned'))) THEN
        RAISE EXCEPTION 'only an archived cycle is deleted, by delete_finished_cycle';
    END IF;
    RETURN OLD;
END $$;

-- Everything of one trial, its history too. Not granted to anybody: the two functions below decide which one. The tables are
-- read from the catalog, children first, as delete_finished_cycle does. Callers hold the transition lock.
CREATE FUNCTION trial_erase(p_cycle uuid) RETURNS void
    LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp AS $$
DECLARE
    todo oid[];
    tab oid;
BEGIN
    PERFORM 1 FROM cycle WHERE id = p_cycle AND trial_owner IS NOT NULL FOR UPDATE;
    IF NOT FOUND THEN RAISE EXCEPTION 'not a trial cycle'; END IF;
    INSERT INTO cycle_delete_ticket VALUES (pg_current_xact_id(), p_cycle);
    DELETE FROM unlock_share s USING unlock_window w WHERE w.id = s.window_id AND w.cycle_id = p_cycle;
    SELECT array_agg(t.oid) INTO todo
      FROM pg_class t JOIN pg_attribute a ON a.attrelid = t.oid AND a.attname = 'cycle_id' AND NOT a.attisdropped
     WHERE t.relnamespace = 'public'::regnamespace AND t.relkind = 'r'
       AND t.oid NOT IN ('retention_purge_record'::regclass);
    WHILE cardinality(todo) > 0 LOOP
        SELECT t INTO tab FROM unnest(todo) t
         WHERE NOT EXISTS (SELECT 1 FROM pg_constraint k WHERE k.contype = 'f' AND k.confrelid = t
                            AND k.conrelid <> t AND k.conrelid = ANY (todo))
         ORDER BY t LIMIT 1;
        IF tab IS NULL THEN RAISE EXCEPTION 'the tables of a cycle refer to each other in a circle'; END IF;
        EXECUTE format('DELETE FROM %s WHERE cycle_id = $1', tab::regclass) USING p_cycle;
        todo := array_remove(todo, tab);
    END LOOP;
    DELETE FROM cycle WHERE id = p_cycle;
    DELETE FROM cycle_delete_ticket WHERE cycle = p_cycle;
END $$;
REVOKE ALL ON FUNCTION trial_erase(uuid) FROM PUBLIC;

-- The button: the owner's own trial only. false = there is no such trial of this person.
CREATE FUNCTION remove_trial_cycle(p_cycle uuid, p_actor text) RETURNS boolean
    LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp AS $$
BEGIN
    PERFORM 1 FROM cycle c JOIN directory d ON d.person_key = c.trial_owner
     WHERE c.id = p_cycle AND lower(d.work_email) = lower(p_actor);
    IF NOT FOUND THEN RETURN false; END IF;
    PERFORM trial_erase(p_cycle);
    RETURN true;
END $$;
REVOKE ALL ON FUNCTION remove_trial_cycle(uuid, text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION remove_trial_cycle(uuid, text) TO surveys_web;

-- After 14 days, whoever asks: the web app when the list or the trial is opened, the unlock service on each pass.
CREATE FUNCTION purge_trial_cycles() RETURNS integer
    LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp AS $$
DECLARE
    old_one uuid;
    n integer := 0;
BEGIN
    FOR old_one IN SELECT id FROM cycle WHERE trial_owner IS NOT NULL AND trial_started < now() - interval '14 days' LOOP
        PERFORM trial_erase(old_one);
        n := n + 1;
    END LOOP;
    RETURN n;
END $$;
REVOKE ALL ON FUNCTION purge_trial_cycles() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION purge_trial_cycles() TO surveys_web, surveys_aggregate;

-- 3. The 1-2-1 (0205) asks for a manager in the directory, which a made-up manager never is: in a trial the owner sees
--    the meeting block of their own opened report all the same, and can confirm. Replaced in place, as 0205 itself does.
DO $$
DECLARE
    def text;
    newdef text;
BEGIN
    SELECT pg_get_functiondef(p.oid) INTO def FROM pg_proc p
     WHERE p.proname = 'one_to_one_relation' AND p.pronamespace = 'public'::regnamespace;
    newdef := replace(def, 'EXISTS (SELECT 1 FROM directory m WHERE',
                           'c.trial_owner IS NOT NULL OR EXISTS (SELECT 1 FROM directory m WHERE');
    IF def IS NULL OR newdef = def THEN
        RAISE EXCEPTION 'one_to_one_relation has an unexpected shape';
    END IF;
    EXECUTE newdef;
END $$;
