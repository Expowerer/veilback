-- Migration 0270 (archive, access to reports and delete are three separate actions). No BEGIN/COMMIT (the applier wraps
-- the file).
--
-- 1. `cycle.archived_at` now only takes a cycle out of the list of cycles. What it did to reports since 0109 is done by
--    `cycle.access_closed_at`, with a reason and a log line in both directions.
-- 2. A cycle that is in the archive when this runs stays closed: nothing reopens by an upgrade.
-- 3. A real cycle is never deleted by delete_finished_cycle (0142).

ALTER TABLE cycle
    ADD COLUMN access_closed_at     timestamptz,
    ADD COLUMN access_closed_by     text,       -- the address of who closed; '' = closed by this upgrade
    ADD COLUMN access_closed_reason text CHECK (length(access_closed_reason) <= 500),
    ADD CONSTRAINT cycle_access_closed_whole CHECK ((access_closed_at IS NULL) = (access_closed_by IS NULL)
                                                AND (access_closed_at IS NULL) = (access_closed_reason IS NULL)),
    ADD CONSTRAINT cycle_access_closed_finished CHECK (access_closed_at IS NULL OR status IN ('released', 'abandoned'));

UPDATE cycle SET access_closed_at = archived_at, access_closed_by = '',
                 access_closed_reason = 'в архіві до розділення архіву та доступу'
 WHERE archived_at IS NOT NULL;
INSERT INTO cycle_change (cycle_id, action, actor, detail)
    SELECT id, 'close_access', '', access_closed_reason FROM cycle WHERE access_closed_at IS NOT NULL;

-- view_as.cycle is `SELECT *`, expanded when the view was made: repeat it after adding a column (see 0061).
CREATE OR REPLACE VIEW view_as.cycle AS SELECT * FROM public.cycle;
GRANT SELECT (access_closed_at) ON cycle TO surveys_notify;

-- Every rule of the database about access to reports moves to the new column, in its latest definition. Replaced in
-- place (as 0194 does), so no later change of a body is lost; an unexpected shape stops the upgrade.
-- Not moved: set_cycle_archived, delete_finished_cycle and cycle_delete_guard (the archive itself), and the two peer
-- choice queues of 0204 (launched cycles, which are never archived).
DO $$
DECLARE
    f text;
    def text;
BEGIN
    FOREACH f IN ARRAY ARRAY['report_share_relation', 'report_share_ended', 'report_share_withdraw', 'one_to_one_relation',
                             'report_manager_of_checked', 'report_recommendation_save', 'hr_sees_scores',
                             'participation_access', 'named_report_recipients'] LOOP
        SELECT pg_get_functiondef(p.oid) INTO STRICT def FROM pg_proc p
         WHERE p.proname = f AND p.pronamespace = 'public'::regnamespace;
        IF position('archived_at' IN def) = 0 THEN
            RAISE EXCEPTION '% has an unexpected shape', f;
        END IF;
        EXECUTE replace(def, 'archived_at', 'access_closed_at');
    END LOOP;
    def := pg_get_viewdef('public.report_share_live'::regclass, true);
    IF position('archived_at' IN def) = 0 THEN
        RAISE EXCEPTION 'report_share_live has an unexpected shape';
    END IF;
    EXECUTE 'CREATE OR REPLACE VIEW public.report_share_live AS ' || replace(def, 'archived_at', 'access_closed_at');
END $$;

-- Close (with a reason) or give back the access to the reports of a finished 360 cycle. 'ok' is the only success.
CREATE FUNCTION set_cycle_access_closed(p_cycle uuid, p_actor text, p_closed boolean, p_reason text) RETURNS text
    LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp AS $$
DECLARE
    why text := btrim(coalesce(p_reason, ''));
BEGIN
    IF p_closed AND (why = '' OR length(why) > 500) THEN RETURN 'reason'; END IF;
    UPDATE cycle SET access_closed_at = CASE WHEN p_closed THEN now() END,
                     access_closed_by = CASE WHEN p_closed THEN p_actor END,
                     access_closed_reason = CASE WHEN p_closed THEN why END
     WHERE id = p_cycle AND kind = '360' AND status IN ('released', 'abandoned')
       AND (access_closed_at IS NULL) = p_closed;
    IF NOT FOUND THEN RETURN 'status'; END IF;
    INSERT INTO cycle_change (cycle_id, action, actor, detail)
    VALUES (p_cycle, CASE WHEN p_closed THEN 'close_access' ELSE 'open_access' END, p_actor, left(why, 500));
    RETURN 'ok';
END $$;
REVOKE ALL ON FUNCTION set_cycle_access_closed(uuid, text, boolean, text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION set_cycle_access_closed(uuid, text, boolean, text) TO surveys_web;

-- A real cycle is not deleted, whatever the run mode of the server.
DO $$
DECLARE
    def text := pg_get_functiondef('delete_finished_cycle(uuid,text,text)'::regprocedure);
    changed text;
BEGIN
    changed := replace(def, 'IF c.archived_at IS NULL THEN',
                       'IF c.real_run THEN RETURN ''real''; END IF;
    IF c.archived_at IS NULL THEN');
    IF changed = def THEN
        RAISE EXCEPTION 'delete_finished_cycle has an unexpected shape';
    END IF;
    EXECUTE changed;
END $$;

-- The 0232 definition plus the real cycle.
CREATE OR REPLACE FUNCTION cycle_delete_guard() RETURNS trigger LANGUAGE plpgsql
    SET search_path = pg_catalog, public, pg_temp AS $$
BEGIN
    IF NOT cycle_delete_open(OLD.id)
       OR (OLD.trial_owner IS NULL
           AND (OLD.real_run OR OLD.archived_at IS NULL OR OLD.status NOT IN ('released', 'abandoned'))) THEN
        RAISE EXCEPTION 'only an archived cycle is deleted, by delete_finished_cycle';
    END IF;
    RETURN OLD;
END $$;
