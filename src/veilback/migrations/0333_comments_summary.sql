-- Migration 0333 (switches «Коментарі підсумком» and «Порівняння з оригіналами»). No BEGIN/COMMIT (the applier wraps
-- the file).
--
-- `comments_summary`: a real cycle may collect comments and give them to the outside AI service, only for one summary
-- per competency. `comments_compare`: a pilot keeps the originals behind those summaries (migration 0334) until a date
-- chosen in the draft. Both are off until the system administrator turns them on; a real cycle needs the confirmation
-- of the security owner (0325).
UPDATE rule_switch SET built = true WHERE code = 'comments_summary';
INSERT INTO rule_switch (code, built) VALUES ('comments_compare', true);

-- NULL = the cycle keeps no originals. Chosen in the draft, fixed at the launch.
ALTER TABLE cycle ADD COLUMN originals_until date;
-- view_as.cycle is `SELECT *`, expanded when the view was made: repeat it after adding a column (see 0061).
CREATE OR REPLACE VIEW view_as.cycle AS SELECT * FROM public.cycle;

CREATE FUNCTION cycle_originals_choice() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER
    SET search_path = pg_catalog, public, pg_temp AS $$
BEGIN
    IF OLD.status <> 'draft' THEN
        IF NEW.originals_until IS DISTINCT FROM OLD.originals_until THEN
            RAISE EXCEPTION 'whether the originals are kept, and until when, is fixed at launch';
        END IF;
        RETURN NEW;
    END IF;
    IF NEW.status <> 'launched' OR NEW.originals_until IS NULL THEN
        RETURN NEW;
    END IF;
    -- a switch turned off since the draft was saved: nothing is kept, and nothing says it is
    IF (SELECT count(*) FROM rule_switch WHERE code IN ('comments_summary', 'comments_compare') AND is_on) < 2 THEN
        NEW.originals_until := NULL;
        RETURN NEW;
    END IF;
    IF NOT (NEW.kind = '360' AND NEW.free_text AND NEW.ai_paraphrase) OR NEW.originals_until <= current_date
       OR NEW.originals_until > current_date + 366
       OR (NEW.closes_at IS NOT NULL AND NEW.originals_until <= NEW.closes_at::date) THEN
        RAISE EXCEPTION 'the originals need comment summaries and a date after the deadline, within a year';
    END IF;
    RETURN NEW;
END $$;
REVOKE ALL ON FUNCTION cycle_originals_choice() FROM PUBLIC;
CREATE TRIGGER cycle_originals_choice BEFORE UPDATE ON cycle FOR EACH ROW EXECUTE FUNCTION cycle_originals_choice();

-- What people of a cycle are told about their comments, one row. `summary` = the summaries rule is on for it and it
-- collects comments for the AI. `kept_until` = the originals are kept until that date (NULL = they are not).
CREATE FUNCTION comment_notice(p_cycle uuid) RETURNS TABLE (summary boolean, kept_until date)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp AS $$
    SELECT x.summary, CASE WHEN x.summary AND rule_on(p_cycle, 'comments_compare') THEN x.originals_until END
      FROM (SELECT COALESCE(c.kind = '360' AND c.free_text AND c.ai_paraphrase
                            AND rule_on(c.id, 'comments_summary'), false) AS summary, c.originals_until
              FROM cycle c WHERE c.id = p_cycle) x
$$;
REVOKE ALL ON FUNCTION comment_notice(uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION comment_notice(uuid) TO surveys_web, surveys_aggregate, surveys_notify;

-- The one case in which a real cycle's comments may go to the outside AI service: summaries, confirmed at its launch.
CREATE FUNCTION summary_ai_allowed(p_cycle uuid) RETURNS boolean
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp AS $$
    SELECT EXISTS (SELECT 1 FROM cycle c JOIN cycle_rule r ON r.cycle_id = c.id
                    WHERE c.id = p_cycle AND c.real_run AND c.free_text AND c.ai_paraphrase AND c.owner_rules
                      AND r.code = 'comments_summary' AND r.is_on AND r.confirmation_id IS NOT NULL)
$$;
-- Whether this installation ever had such a cycle: only then may an AI key stay set while other real cycles open.
CREATE FUNCTION summary_ai_ever() RETURNS boolean
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp AS $$
    SELECT EXISTS (SELECT 1 FROM cycle_rule r JOIN cycle c ON c.id = r.cycle_id
                    WHERE c.real_run AND r.code = 'comments_summary' AND r.is_on AND r.confirmation_id IS NOT NULL)
$$;
REVOKE ALL ON FUNCTION summary_ai_allowed(uuid), summary_ai_ever() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION summary_ai_allowed(uuid), summary_ai_ever() TO surveys_aggregate;
GRANT EXECUTE ON FUNCTION rule_on(uuid, text) TO surveys_notify;

-- A real cycle: the AI stays refused unless the summaries rule was confirmed for it.
DO $$
DECLARE
    def text;
    newdef text;
BEGIN
    SELECT pg_get_functiondef('real_run_launch_check()'::regprocedure) INTO def;
    newdef := replace(def, 'WHEN c.ai_paraphrase THEN ''outside_ai''',
        'WHEN c.ai_paraphrase AND NOT (c.free_text AND c.owner_rules AND EXISTS (SELECT 1 FROM cycle_rule r' || chr(10)
        || '                 WHERE r.cycle_id = c.id AND r.code = ''comments_summary'' AND r.is_on' || chr(10)
        || '                 AND r.confirmation_id IS NOT NULL)) THEN ''outside_ai''');
    IF newdef = def THEN
        RAISE EXCEPTION 'real_run_launch_check has an unexpected shape';
    END IF;
    EXECUTE newdef;
END $$;
