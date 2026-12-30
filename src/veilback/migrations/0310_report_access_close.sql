-- Migration 0310 (HR closes ONE published report and opens it again, with a reason; every step is logged). No
-- BEGIN/COMMIT (the applier wraps the file).
--
-- A closed report is read by nobody, like the reports of a cycle whose access is closed (0270): the web app has that rule
-- in `repo_report.OPEN_REPORT`; here every function and view of the database that reads results gets it too. A closed
-- cycle stays as it is: no report of it is closed or opened on its own.

ALTER TABLE report
    ADD COLUMN access_closed_at     timestamptz,
    ADD COLUMN access_closed_by     text,
    ADD COLUMN access_closed_reason text CHECK (length(access_closed_reason) <= 500),
    ADD CONSTRAINT report_access_closed_whole CHECK ((access_closed_at IS NULL) = (access_closed_by IS NULL)
                                                 AND (access_closed_at IS NULL) = (access_closed_reason IS NULL)),
    ADD CONSTRAINT report_access_closed_published CHECK (access_closed_at IS NULL OR released_at IS NOT NULL);
GRANT SELECT (access_closed_at) ON report TO surveys_notify;

-- Who closed or opened which report, when and why. It goes when the report goes.
CREATE TABLE report_access_log (
    id       bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    cycle_id uuid NOT NULL,
    reviewee text NOT NULL,
    closed   boolean NOT NULL,
    actor    text NOT NULL,
    reason   text NOT NULL,
    at       timestamptz NOT NULL DEFAULT now(),
    FOREIGN KEY (cycle_id, reviewee) REFERENCES report (cycle_id, reviewee) ON DELETE CASCADE
);
CREATE INDEX report_access_log_report ON report_access_log (cycle_id, reviewee);
GRANT SELECT ON report_access_log TO surveys_web;

DO $$
DECLARE
    def text;
    newdef text;
BEGIN
    SELECT pg_get_constraintdef(oid) INTO def FROM pg_constraint
     WHERE conname = 'cycle_audit_action_check' AND conrelid = 'cycle_audit'::regclass;
    newdef := regexp_replace(def, '\](\)+)\s*$', ', ''report_close''::text, ''report_reopen''::text]\1');
    IF def IS NULL OR newdef = def THEN
        RAISE EXCEPTION 'cycle_audit_action_check has an unexpected shape: %', def;
    END IF;
    ALTER TABLE cycle_audit DROP CONSTRAINT cycle_audit_action_check;
    EXECUTE 'ALTER TABLE cycle_audit ADD CONSTRAINT cycle_audit_action_check ' || newdef;
END $$;

-- Every rule of the database that reads results skips a closed report. Replaced in place (as 0270 does), so no later
-- change of a body is lost; an unexpected shape stops the upgrade. Not changed: report_share_withdraw (taking access
-- back only narrows).
DO $$
DECLARE
    f text;
    def text;
    changed text;
BEGIN
    FOREACH f IN ARRAY ARRAY['hr_sees_scores', 'named_report_recipients', 'one_to_one_relation',
                             'report_followup_waiting', 'report_manager_of_checked', 'report_self_share_mine',
                             'report_share_ended', 'report_share_relation'] LOOP
        SELECT pg_get_functiondef(p.oid) INTO STRICT def FROM pg_proc p
         WHERE p.proname = f AND p.pronamespace = 'public'::regnamespace;
        changed := replace(def, 'c.access_closed_at IS NULL',
                           '(c.access_closed_at IS NULL AND r.access_closed_at IS NULL)');
        IF changed = def THEN
            RAISE EXCEPTION '% has an unexpected shape', f;
        END IF;
        EXECUTE changed;
    END LOOP;
    -- the two writes of the recommendations look at the cycle and at the report one after the other
    FOREACH f IN ARRAY ARRAY['report_followup_save', 'report_recommendation_save'] LOOP
        SELECT pg_get_functiondef(p.oid) INTO STRICT def FROM pg_proc p
         WHERE p.proname = f AND p.pronamespace = 'public'::regnamespace;
        changed := replace(def, 'FROM report x', 'FROM (SELECT * FROM report WHERE access_closed_at IS NULL) x');
        IF changed = def THEN
            RAISE EXCEPTION '% has an unexpected shape', f;
        END IF;
        EXECUTE changed;
    END LOOP;
    FOREACH f IN ARRAY ARRAY['report_share_live', 'report_self_share_live'] LOOP
        def := pg_get_viewdef(('public.' || f)::regclass, true);
        changed := replace(def, 'c.access_closed_at IS NULL',
                           '(c.access_closed_at IS NULL AND r.access_closed_at IS NULL)');
        IF changed = def THEN
            RAISE EXCEPTION '% has an unexpected shape', f;
        END IF;
        EXECUTE 'CREATE OR REPLACE VIEW public.' || f || ' AS ' || changed;
    END LOOP;
END $$;

-- Close (p_closed) or open again ONE published report. 'ok' is the only success. Who: the HR right today, and in a cycle
-- with `owner_rules` also the HR list of that cycle; never on the report about oneself (that answer is the same as for a
-- report that is not there).
CREATE FUNCTION set_report_access_closed(p_actor text, p_cycle uuid, p_reviewee text, p_closed boolean, p_reason text)
    RETURNS text LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp AS $$
DECLARE
    why text := btrim(coalesce(p_reason, ''));
    me text;
    c record;
    r record;
BEGIN
    IF coalesce(current_setting('surveys.act_as', true), '') <> '' THEN RETURN 'refused'; END IF;
    SELECT d.person_key INTO me FROM directory d
      JOIN directory_grant g ON g.person_key = d.person_key AND g.scope = 'surveys_hr'
     WHERE lower(d.work_email) = lower(p_actor) LIMIT 1;
    IF me IS NULL THEN RETURN 'refused'; END IF;
    SELECT x.owner_rules, x.kind, x.status, x.access_closed_at, x.trial_owner INTO c FROM cycle x
     WHERE x.id = p_cycle FOR UPDATE;
    IF NOT FOUND OR (c.owner_rules AND NOT EXISTS (
            SELECT 1 FROM cycle_hr_viewer v WHERE v.cycle_id = p_cycle AND v.person_key = me)) THEN
        RETURN 'refused';
    END IF;
    IF why = '' OR length(why) > 500 THEN RETURN 'reason'; END IF;
    IF c.kind <> '360' OR c.status NOT IN ('closed', 'released') OR c.access_closed_at IS NOT NULL
            OR c.trial_owner IS NOT NULL THEN
        RETURN 'status';
    END IF;
    SELECT x.reviewee, x.reviewee_person, x.released_at, x.access_closed_at, x.audit_ref INTO r FROM report x
     WHERE x.cycle_id = p_cycle AND lower(x.reviewee) = lower(p_reviewee) FOR UPDATE;
    IF NOT FOUND OR r.reviewee_person = me OR lower(r.reviewee) = lower(p_actor) THEN RETURN 'refused'; END IF;
    IF r.released_at IS NULL OR (r.access_closed_at IS NULL) <> p_closed THEN RETURN 'status'; END IF;
    UPDATE report SET access_closed_at = CASE WHEN p_closed THEN now() END,
                      access_closed_by = CASE WHEN p_closed THEN lower(p_actor) END,
                      access_closed_reason = CASE WHEN p_closed THEN why END
     WHERE cycle_id = p_cycle AND reviewee = r.reviewee;
    INSERT INTO report_access_log (cycle_id, reviewee, closed, actor, reason)
    VALUES (p_cycle, r.reviewee, p_closed, lower(p_actor), why);
    INSERT INTO cycle_audit (cycle_id, action, actor, detail)  -- never a name
    VALUES (p_cycle, CASE WHEN p_closed THEN 'report_close' ELSE 'report_reopen' END, lower(p_actor),
            'report ' || r.audit_ref);
    RETURN 'ok';
END $$;
REVOKE ALL ON FUNCTION set_report_access_closed(text, uuid, text, boolean, text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION set_report_access_closed(text, uuid, text, boolean, text) TO surveys_web;
