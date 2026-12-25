-- Migration 0206 (participation by name, after the close and after the answers are destroyed). No BEGIN/COMMIT (the
-- applier wraps the file).
--
-- Only for a person on the HR list of the cycle, only for a cycle with the new rules, and only two words: all forms sent
-- or not all. No number, no reviewed person, no time. A person who was given one or two forms about other people is not
-- shown (the word would say whether one report has their answer). That is decided by the forms GIVEN OUT, never by the
-- kept ones, and a declined form counts as not sent: so neither word tells that somebody declined. There is no list under
-- 10 people. Nothing here can change any
-- more when it is shown: the collection is over and the answers are gone.
--
-- Who is on the HR list is read from the list of the cycle itself, together with the HR right today: not from whether
-- there is a report whose scores the reader may see. «The answers are gone» is the record of the aggregation
-- (`cycle_aggregation_time`, 0047), not only an empty table.
CREATE FUNCTION participation_access(p_actor text, p_cycle uuid) RETURNS text
    LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp AS $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM cycle_hr_viewer v
                     JOIN directory me ON me.person_key = v.person_key AND lower(me.work_email) = lower(p_actor)
                     JOIN directory_grant g ON g.person_key = v.person_key AND g.scope = 'surveys_hr'
                    WHERE v.cycle_id = p_cycle)
       OR NOT EXISTS (SELECT 1 FROM cycle_aggregation_time a WHERE a.cycle_id = p_cycle) THEN
        RETURN 'no';
    END IF;
    IF NOT EXISTS (SELECT 1 FROM cycle c WHERE c.id = p_cycle AND c.kind = '360' AND c.owner_rules
                                    AND c.archived_at IS NULL AND c.status IN ('closed', 'released')) THEN
        RETURN 'no';
    END IF;
    IF EXISTS (SELECT 1 FROM submission s WHERE s.cycle_id = p_cycle)
       OR EXISTS (SELECT 1 FROM cycle_cancel_request q WHERE q.cycle_id = p_cycle) THEN
        RETURN 'no';
    END IF;
    RETURN 'yes';
END $$;
REVOKE ALL ON FUNCTION participation_access(text, uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION participation_access(text, uuid) TO surveys_web;

-- `state`: 'all' | 'not_all' | 'hidden'. No rows = no right, or fewer than 10 people. Every opening by somebody with the
-- right is written down, also of an empty list.
CREATE FUNCTION participation_list(p_actor text, p_cycle uuid) RETURNS TABLE (name text, state text)
    LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp AS $$
BEGIN
    IF participation_access(p_actor, p_cycle) <> 'yes' THEN
        RETURN;
    END IF;
    INSERT INTO cycle_audit (cycle_id, action, actor, detail)
    VALUES (p_cycle, 'participation_list', lower(p_actor), 'opened');
    RETURN QUERY
        WITH people AS (
            SELECT lower(p.reviewer) AS email,
                   count(*) FILTER (WHERE lower(p.reviewer) <> lower(p.reviewee)) AS others,
                   count(*) FILTER (WHERE p.declined OR NOT p.done OR EXISTS (
                       SELECT 1 FROM hr_marked_done h WHERE (h.cycle_id, h.reviewee, h.reviewer, h.role)
                                                          = (p.cycle_id, p.reviewee, p.reviewer, p.role))) AS missing
              FROM participant p
             WHERE p.cycle_id = p_cycle AND p.approved AND NOT form_cannot_count(p.cycle_id, p.reviewer)
             GROUP BY lower(p.reviewer))
        SELECT coalesce(d.display_name, x.email),
               CASE WHEN x.others BETWEEN 1 AND 2 THEN 'hidden'
                    WHEN x.missing = 0 THEN 'all' ELSE 'not_all' END
          FROM people x LEFT JOIN directory d ON lower(d.work_email) = x.email
         WHERE (SELECT count(*) FROM people) >= 10
         ORDER BY 1;
END $$;
REVOKE ALL ON FUNCTION participation_list(text, uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION participation_list(text, uuid) TO surveys_web;

DO $$
DECLARE
    con text;
    def text;
    newdef text;
BEGIN
    SELECT pg_get_constraintdef(oid) INTO def FROM pg_constraint
     WHERE conname = 'cycle_audit_action_check' AND conrelid = 'cycle_audit'::regclass;
    newdef := regexp_replace(def, '\](\)+)\s*$', ', ''participation_list''::text]\1');
    IF def IS NULL OR newdef = def THEN
        RAISE EXCEPTION 'cycle_audit_action_check has an unexpected shape: %', def;
    END IF;
    ALTER TABLE cycle_audit DROP CONSTRAINT cycle_audit_action_check;
    EXECUTE 'ALTER TABLE cycle_audit ADD CONSTRAINT cycle_audit_action_check ' || newdef;
END $$;
