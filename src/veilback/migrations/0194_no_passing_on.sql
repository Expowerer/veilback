-- Migration 0194 (no links to a report and no recommendations in a cycle with `owner_rules`). No BEGIN/COMMIT.

-- The 0109 definition; `report_share_create` asks it first, so nobody shares in such a cycle whatever the deployment says.
CREATE OR REPLACE FUNCTION report_share_relation(p_actor text, p_cycle uuid, p_reviewee text) RETURNS text
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp AS $$
    SELECT CASE WHEN me.person_key = r.reviewee_person THEN 'reviewee'
                WHEN me.person_key IN (r.access_manager_person, r.access_manager2_person) THEN 'manager' END
      FROM report r JOIN cycle c ON c.id = r.cycle_id
      JOIN directory me ON lower(me.work_email) = lower(p_actor)
     WHERE c.archived_at IS NULL AND NOT c.owner_rules AND r.cycle_id = p_cycle AND lower(r.reviewee) = lower(p_reviewee)
       AND r.released_at IS NOT NULL AND c.status IN ('closed', 'released') AND c.kind = '360'
       AND c.report_access_level IN ('share', 'full') AND c.share_announced AND NOT r.reviewee_left
       AND EXISTS (SELECT 1 FROM directory d WHERE d.person_key = r.reviewee_person)
     LIMIT 1
$$;

-- Recommendations (0165) cannot be written for such a cycle: the function's own check of the cycle gets the flag.
DO $$
DECLARE
    def text := pg_get_functiondef('report_recommendation_save(text,text,uuid,text,integer,jsonb)'::regprocedure);
    changed text;
BEGIN
    changed := replace(def, 'AND c.report_check AND c.archived_at IS NULL',
                       'AND c.report_check AND NOT c.owner_rules AND c.archived_at IS NULL');
    IF changed = def THEN
        RAISE EXCEPTION 'report_recommendation_save has an unexpected shape';
    END IF;
    EXECUTE changed;
END $$;
