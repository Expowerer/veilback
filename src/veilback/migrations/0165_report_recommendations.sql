-- Migration 0165 (recommendations in a report). No BEGIN/COMMIT (the applier wraps the file).
--
-- Only cycles with the check step (0120). The words are the report's own copy: a later change of the library (0160)
-- changes no report. One encrypted value per report, like `report.summary` (0120). The web role reads the table; it is
-- written only by the function below, which decides who may:
--   not checked yet          -> HR, never about themselves;
--   checked, not opened yet  -> a manager this report is open to (the persons fixed at launch, as in 0121);
--   opened to the person     -> nobody any more.
CREATE TABLE report_recommendation (
    cycle_id        uuid NOT NULL,
    reviewee        text NOT NULL,
    recommendations jsonb NOT NULL CHECK (report_is_sealed(recommendations)),
    version         integer NOT NULL DEFAULT 1,
    hr_by           text,
    hr_at           timestamptz,
    manager_by      text,
    manager_at      timestamptz,
    PRIMARY KEY (cycle_id, reviewee),
    CHECK ((hr_by IS NULL) = (hr_at IS NULL)),
    CHECK ((manager_by IS NULL) = (manager_at IS NULL)),
    FOREIGN KEY (cycle_id, reviewee) REFERENCES report (cycle_id, reviewee) ON DELETE CASCADE
);
GRANT SELECT ON report_recommendation TO surveys_web;

-- `p_as` = 'hr' | 'manager'; `p_version` = the version the writer had on screen, 0 = none was stored.
-- 'ok' | 'moved' (somebody saved meanwhile) | 'refused' (no right, or not this step: one answer for all of it).
CREATE FUNCTION report_recommendation_save(p_actor text, p_as text, p_cycle uuid, p_reviewee text, p_version integer, p_body jsonb)
RETURNS text LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp AS $$
DECLARE
    r record;
    me text;
    allowed boolean;
    stored integer;
BEGIN
    IF p_body IS NULL OR p_version IS NULL THEN
        RETURN 'refused';
    END IF;
    -- the cycle first, then the report: the order of every other step, so a mark or an opening waits or is seen
    PERFORM 1 FROM cycle c WHERE c.id = p_cycle AND c.status = 'closed' AND c.report_check AND c.archived_at IS NULL FOR UPDATE;
    IF NOT FOUND THEN
        RETURN 'refused';
    END IF;
    SELECT x.reviewee, x.reviewee_person, x.checked_at, x.released_at, x.audit_ref INTO r FROM report x
     WHERE x.cycle_id = p_cycle AND lower(x.reviewee) = lower(p_reviewee) FOR UPDATE;
    IF NOT FOUND OR r.released_at IS NOT NULL THEN
        RETURN 'refused';
    END IF;
    IF p_as = 'hr' THEN
        SELECT d.person_key INTO me FROM directory d WHERE lower(d.work_email) = lower(p_actor) ORDER BY d.work_email LIMIT 1;
        allowed := r.checked_at IS NULL AND me IS NOT NULL AND me IS DISTINCT FROM r.reviewee_person
                   AND lower(p_actor) <> lower(r.reviewee)
                   AND EXISTS (SELECT 1 FROM directory_grant g WHERE g.person_key = me AND g.scope = 'surveys_hr');
    ELSIF p_as = 'manager' THEN  -- the relation itself needs the mark
        allowed := one_to_one_relation(p_actor, p_cycle, p_reviewee) = 'manager';
    END IF;
    IF allowed IS DISTINCT FROM true THEN
        RETURN 'refused';
    END IF;
    SELECT t.version INTO stored FROM report_recommendation t WHERE t.cycle_id = p_cycle AND t.reviewee = r.reviewee;
    IF coalesce(stored, 0) <> p_version THEN
        RETURN 'moved';
    END IF;
    INSERT INTO report_recommendation AS t (cycle_id, reviewee, recommendations, hr_by, hr_at, manager_by, manager_at)
    VALUES (p_cycle, r.reviewee, p_body,
            CASE WHEN p_as = 'hr' THEN lower(p_actor) END, CASE WHEN p_as = 'hr' THEN clock_timestamp() END,
            CASE WHEN p_as = 'manager' THEN lower(p_actor) END, CASE WHEN p_as = 'manager' THEN clock_timestamp() END)
    ON CONFLICT (cycle_id, reviewee) DO UPDATE SET recommendations = EXCLUDED.recommendations, version = t.version + 1,
        hr_by = coalesce(EXCLUDED.hr_by, t.hr_by), hr_at = coalesce(EXCLUDED.hr_at, t.hr_at),
        manager_by = coalesce(EXCLUDED.manager_by, t.manager_by), manager_at = coalesce(EXCLUDED.manager_at, t.manager_at);
    INSERT INTO cycle_audit (cycle_id, action, actor, detail)
    VALUES (p_cycle, 'report_tips', lower(p_actor), p_as || '; report ' || r.audit_ref);  -- never a name or a text
    RETURN 'ok';
END $$;
REVOKE ALL ON FUNCTION report_recommendation_save(text, text, uuid, text, integer, jsonb) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION report_recommendation_save(text, text, uuid, text, integer, jsonb) TO surveys_web;

DO $$
DECLARE
    def text;
    newdef text;
BEGIN
    SELECT pg_get_constraintdef(oid) INTO def FROM pg_constraint
     WHERE conname = 'cycle_audit_action_check' AND conrelid = 'cycle_audit'::regclass;
    newdef := regexp_replace(def, '\]\)\)\)\s*$', ', ''report_tips''::text])))');
    IF def IS NULL OR newdef = def THEN
        RAISE EXCEPTION 'cycle_audit_action_check has an unexpected shape: %', def;
    END IF;
    ALTER TABLE cycle_audit DROP CONSTRAINT cycle_audit_action_check;
    EXECUTE 'ALTER TABLE cycle_audit ADD CONSTRAINT cycle_audit_action_check ' || newdef;
END $$;
