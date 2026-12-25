-- Migration 0205 (with the new rules the 1-2-1 starts when the report is opened; a named recipient gets a letter and no
-- task). With the new rules the meeting is the DIRECT manager's: the second manager has it only when the report has no
-- direct manager who can sign in (in the directory, and not added by hand without having joined, 0151). Somebody who
-- cannot sign in holds no meeting. No BEGIN/COMMIT (the applier wraps the file).

-- Whether `p_me` (a person key) holds the 1-2-1 of a report with these two managers.
CREATE FUNCTION one_to_one_leader(p_owner_rules boolean, p_me text, p_manager text, p_manager2 text) RETURNS boolean
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp AS $$
    SELECT coalesce(CASE WHEN NOT p_owner_rules THEN p_me IN (p_manager, p_manager2)
                         WHEN EXISTS (SELECT 1 FROM manual_person h WHERE h.person_key = p_me AND h.joined_at IS NULL) THEN false
                         WHEN EXISTS (SELECT 1 FROM directory d WHERE d.person_key = p_manager AND NOT EXISTS (
                                  SELECT 1 FROM manual_person h WHERE h.person_key = d.person_key AND h.joined_at IS NULL))
                         THEN p_me = p_manager
                         ELSE p_me = p_manager2 END, false)
$$;
REVOKE ALL ON FUNCTION one_to_one_leader(boolean, text, text, text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION one_to_one_leader(boolean, text, text, text) TO surveys_web, surveys_notify;

-- The 0121 definition; with `owner_rules` it asks for the opened report instead of the check mark.
CREATE OR REPLACE FUNCTION one_to_one_relation(p_actor text, p_cycle uuid, p_reviewee text) RETURNS text
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp AS $$
    SELECT CASE WHEN me.person_key = r.reviewee_person THEN CASE WHEN r.released_at IS NOT NULL AND (
                    EXISTS (SELECT 1 FROM directory m WHERE one_to_one_leader(c.owner_rules, m.person_key,
                                r.access_manager_person, r.access_manager2_person))
                    OR EXISTS (SELECT 1 FROM one_to_one o WHERE (o.cycle_id, o.reviewee) = (r.cycle_id, r.reviewee) AND o.link IS NOT NULL))
                    THEN 'reviewee' END
                WHEN one_to_one_leader(c.owner_rules, me.person_key, r.access_manager_person, r.access_manager2_person)
                THEN 'manager' END
      FROM report r JOIN cycle c ON c.id = r.cycle_id
      JOIN directory me ON lower(me.work_email) = lower(p_actor)
     WHERE c.archived_at IS NULL AND c.report_check AND c.status IN ('closed', 'released')
       AND r.cycle_id = p_cycle AND lower(r.reviewee) = lower(p_reviewee)
       AND CASE WHEN c.owner_rules THEN r.released_at ELSE r.checked_at END IS NOT NULL AND NOT r.reviewee_left
       AND EXISTS (SELECT 1 FROM directory d WHERE d.person_key = r.reviewee_person)
     LIMIT 1
$$;

-- The manager writes into the recommendations (0165) only between HR's check mark and the opening, so that right cannot
-- wait for the opening as the 1-2-1 does: it keeps the question the 0121 relation asked, under a name of its own.
CREATE FUNCTION report_manager_of_checked(p_actor text, p_cycle uuid, p_reviewee text) RETURNS boolean
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp AS $$
    SELECT EXISTS (
        SELECT 1 FROM report r JOIN cycle c ON c.id = r.cycle_id
          JOIN directory me ON lower(me.work_email) = lower(p_actor)
         WHERE c.archived_at IS NULL AND c.report_check AND c.status IN ('closed', 'released')
           AND r.cycle_id = p_cycle AND lower(r.reviewee) = lower(p_reviewee)
           AND r.checked_at IS NOT NULL AND NOT r.reviewee_left
           AND me.person_key IS DISTINCT FROM r.reviewee_person
           AND me.person_key IN (r.access_manager_person, r.access_manager2_person)
           AND EXISTS (SELECT 1 FROM directory d WHERE d.person_key = r.reviewee_person))
$$;
REVOKE ALL ON FUNCTION report_manager_of_checked(text, uuid, text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION report_manager_of_checked(text, uuid, text) TO surveys_web;
DO $$
DECLARE
    def text;
    newdef text;
BEGIN
    SELECT pg_get_functiondef(p.oid) INTO def FROM pg_proc p
     WHERE p.proname = 'report_recommendation_save' AND p.pronamespace = 'public'::regnamespace;
    newdef := replace(def, 'one_to_one_relation(p_actor, p_cycle, p_reviewee) = ''manager''',
                           'report_manager_of_checked(p_actor, p_cycle, p_reviewee)');
    IF def IS NULL OR newdef = def THEN
        RAISE EXCEPTION 'report_recommendation_save has an unexpected shape';
    END IF;
    EXECUTE newdef;
END $$;

GRANT SELECT (report_check) ON cycle TO surveys_notify;

-- Recipients of an opened report who were named one by one and are not its managers: they are told that it is there.
-- Rows of the role 'named' come with the access rules; without them this returns nothing.
CREATE FUNCTION named_report_recipients(p_since timestamptz)
    RETURNS TABLE (cycle_id uuid, email text, released_at timestamptz)
    LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp AS $$
    SELECT r.cycle_id, lower(d.work_email), r.released_at
      FROM report r
      JOIN cycle c ON c.id = r.cycle_id AND c.owner_rules AND c.archived_at IS NULL
      JOIN report_recipient x ON x.cycle_id = r.cycle_id AND lower(x.reviewee) = lower(r.reviewee) AND x.role = 'named'
      JOIN directory d ON d.person_key = x.person_key
     WHERE r.released_at > p_since AND NOT r.reviewee_left
       AND d.person_key IS DISTINCT FROM r.reviewee_person
       AND d.person_key IS DISTINCT FROM r.access_manager_person
       AND d.person_key IS DISTINCT FROM r.access_manager2_person
$$;
REVOKE ALL ON FUNCTION named_report_recipients(timestamptz) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION named_report_recipients(timestamptz) TO surveys_notify;
