-- Migration 0295 (recommendations in a report under the rules of 0190). No BEGIN/COMMIT (the applier wraps the file).
--
-- Two settings of a cycle, both off, both fixed once it is launched. HR's check of a recommendation is the approval of the
-- library text (0160): HR reads no report, so nothing per person waits for HR. A manager and the person get a report at
-- the same moment, so the person sees recommendations only after the direct manager has saved them:
--   opened, not saved yet -> the direct manager (the one who holds the 1-2-1) sees a draft; nobody else sees anything;
--   saved with a text     -> every reader of the report sees it.
ALTER TABLE cycle ADD COLUMN tips_in_report boolean NOT NULL DEFAULT false;
ALTER TABLE cycle ADD COLUMN low_reminder boolean NOT NULL DEFAULT false;
GRANT SELECT (tips_in_report, low_reminder), UPDATE (tips_in_report, low_reminder) ON cycle TO surveys_web;
-- view_as.cycle is `SELECT *`, expanded when the view was made: repeat it after adding a column (see 0061).
CREATE OR REPLACE VIEW view_as.cycle AS SELECT * FROM public.cycle;

CREATE FUNCTION cycle_followup_fixed() RETURNS trigger LANGUAGE plpgsql SET search_path = pg_catalog, public, pg_temp AS $$
BEGIN
    RAISE EXCEPTION 'these settings are fixed once the cycle is launched';
END $$;
CREATE TRIGGER cycle_followup_fixed BEFORE UPDATE OF tips_in_report, low_reminder ON cycle FOR EACH ROW
    WHEN (OLD.status <> 'draft' AND (NEW.tips_in_report, NEW.low_reminder) IS DISTINCT FROM (OLD.tips_in_report, OLD.low_reminder))
    EXECUTE FUNCTION cycle_followup_fixed();

ALTER TABLE report_recommendation ADD COLUMN published_at timestamptz;  -- from when the person sees it

-- 'ok' | 'moved' (somebody saved meanwhile) | 'refused' (no right, or not this step: one answer for all of it).
-- `p_filled` = there is a text to show. The version, the audit row and the sealed value are those of 0165.
CREATE FUNCTION report_followup_save(p_actor text, p_cycle uuid, p_reviewee text, p_version integer, p_body jsonb,
                                     p_filled boolean)
RETURNS text LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp AS $$
DECLARE
    r record;
    stored integer;
BEGIN
    IF p_body IS NULL OR p_version IS NULL THEN
        RETURN 'refused';
    END IF;
    PERFORM 1 FROM cycle c WHERE c.id = p_cycle AND c.owner_rules AND c.tips_in_report AND c.status IN ('closed', 'released')
        AND c.access_closed_at IS NULL FOR UPDATE;
    IF NOT FOUND THEN
        RETURN 'refused';
    END IF;
    SELECT x.reviewee, x.released_at, x.audit_ref INTO r FROM report x
     WHERE x.cycle_id = p_cycle AND lower(x.reviewee) = lower(p_reviewee) FOR UPDATE;
    IF NOT FOUND OR r.released_at IS NULL OR one_to_one_relation(p_actor, p_cycle, p_reviewee) IS DISTINCT FROM 'manager' THEN
        RETURN 'refused';
    END IF;
    SELECT t.version INTO stored FROM report_recommendation t WHERE t.cycle_id = p_cycle AND t.reviewee = r.reviewee;
    IF coalesce(stored, 0) <> p_version THEN
        RETURN 'moved';
    END IF;
    INSERT INTO report_recommendation AS t (cycle_id, reviewee, recommendations, manager_by, manager_at, published_at)
    VALUES (p_cycle, r.reviewee, p_body, lower(p_actor), clock_timestamp(),
            CASE WHEN p_filled THEN clock_timestamp() END)
    ON CONFLICT (cycle_id, reviewee) DO UPDATE SET recommendations = EXCLUDED.recommendations, version = t.version + 1,
        manager_by = EXCLUDED.manager_by, manager_at = EXCLUDED.manager_at,
        published_at = coalesce(t.published_at, EXCLUDED.published_at);
    INSERT INTO cycle_audit (cycle_id, action, actor, detail)
    VALUES (p_cycle, 'report_tips', lower(p_actor), 'manager; report ' || r.audit_ref);  -- never a name or a text
    RETURN 'ok';
END $$;
REVOKE ALL ON FUNCTION report_followup_save(text, uuid, text, integer, jsonb, boolean) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION report_followup_save(text, uuid, text, integer, jsonb, boolean) TO surveys_web;
