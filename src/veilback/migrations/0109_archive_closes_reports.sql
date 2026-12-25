-- surveys database, migration 0109 (archiving a cycle closes its reports). No BEGIN/COMMIT (the applier wraps the file).
-- While `cycle.archived_at` is set, a shared link does not open, nothing can be shared or withdrawn and no access is
-- listed. Nothing is deleted or changed: restoring the cycle gives every access back (its 90 days keep running).
-- The web's own queries carry the same rule (web/repo_report.OPEN_REPORT). Owners and grants of the objects stay.

-- The 0079 view, without archived cycles.
CREATE OR REPLACE VIEW report_share_live AS
    SELECT s.id, s.cycle_id, s.reviewee, s.recipient_person, s.shared_by_person, s.relation, s.created_at, s.expires_at
      FROM report_share s
      JOIN report r ON r.cycle_id = s.cycle_id AND r.reviewee = s.reviewee
      JOIN cycle c ON c.id = r.cycle_id
     WHERE c.archived_at IS NULL AND s.withdrawn_at IS NULL AND s.expires_at > now()
       AND r.released_at IS NOT NULL AND c.status IN ('closed', 'released') AND c.kind = '360'
       AND c.report_access_level IN ('share', 'full') AND c.share_announced AND NOT r.reviewee_left
       AND EXISTS (SELECT 1 FROM directory d WHERE d.person_key = r.reviewee_person)
       AND EXISTS (SELECT 1 FROM directory d WHERE d.person_key = s.recipient_person);

-- The 0104 definition, without archived cycles (report_share_create asks it first).
CREATE OR REPLACE FUNCTION report_share_relation(p_actor text, p_cycle uuid, p_reviewee text) RETURNS text
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp AS $$
    SELECT CASE WHEN me.person_key = r.reviewee_person THEN 'reviewee'
                WHEN me.person_key IN (r.access_manager_person, r.access_manager2_person) THEN 'manager' END
      FROM report r JOIN cycle c ON c.id = r.cycle_id
      JOIN directory me ON lower(me.work_email) = lower(p_actor)
     WHERE c.archived_at IS NULL AND r.cycle_id = p_cycle AND lower(r.reviewee) = lower(p_reviewee)
       AND r.released_at IS NOT NULL AND c.status IN ('closed', 'released') AND c.kind = '360'
       AND c.report_access_level IN ('share', 'full') AND c.share_announced AND NOT r.reviewee_left
       AND EXISTS (SELECT 1 FROM directory d WHERE d.person_key = r.reviewee_person)
     LIMIT 1
$$;

-- The 0079 definition, without archived cycles (else every access would be listed as ended).
CREATE OR REPLACE FUNCTION report_share_ended(p_actor text, p_cycle uuid, p_reviewee text)
RETURNS TABLE (recipient_name text, relation text, created_at timestamptz, ended_at timestamptz, withdrawn boolean)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp AS $$
    SELECT COALESCE(d.display_name, d.work_email), s.relation, s.created_at,
           COALESCE(s.withdrawn_at, CASE WHEN s.expires_at <= now() THEN s.expires_at END), s.withdrawn_at IS NOT NULL
      FROM report_share s
      JOIN report r ON r.cycle_id = s.cycle_id AND r.reviewee = s.reviewee
      JOIN directory me ON lower(me.work_email) = lower(p_actor) AND me.person_key = r.reviewee_person
      JOIN cycle c ON c.id = s.cycle_id AND c.archived_at IS NULL
      LEFT JOIN directory d ON d.person_key = s.recipient_person
     WHERE s.cycle_id = p_cycle AND lower(s.reviewee) = lower(p_reviewee)
       AND NOT EXISTS (SELECT 1 FROM report_share_live l WHERE l.id = s.id)
     ORDER BY s.created_at, s.id
$$;

-- The 0072 definition, not for an archived cycle.
CREATE OR REPLACE FUNCTION report_share_withdraw(p_actor text, p_share bigint) RETURNS boolean
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp AS $$
DECLARE
    me text;
    cid uuid;
BEGIN
    SELECT d.person_key INTO me FROM directory d WHERE lower(d.work_email) = lower(p_actor);
    UPDATE report_share s SET withdrawn_at = now(), withdrawn_by_person = me
      FROM report r
     WHERE s.id = p_share AND s.withdrawn_at IS NULL AND r.cycle_id = s.cycle_id AND r.reviewee = s.reviewee
       AND (s.shared_by_person = me OR r.reviewee_person = me)
       AND NOT EXISTS (SELECT 1 FROM cycle c WHERE c.id = s.cycle_id AND c.archived_at IS NOT NULL)
    RETURNING s.cycle_id INTO cid;
    IF cid IS NULL THEN
        RETURN false;
    END IF;
    INSERT INTO cycle_audit (cycle_id, action, actor, detail)
    VALUES (cid, 'report_share_withdraw', lower(p_actor), 'share #' || p_share);
    RETURN true;
END $$;

-- The mail job holds back mail about the reports of an archived cycle.
GRANT SELECT (archived_at) ON cycle TO surveys_notify;
