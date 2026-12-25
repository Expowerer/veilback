-- Migration 0235 (letters: every opened report is announced; the second manager is told; one reason per manager set by
-- hand). No BEGIN/COMMIT (the applier wraps the file).

-- The opening time of the newest report the manager's last 1-2-1 letter announced. A report opened after it, on the same
-- day too, brings one more letter. NULL = a row of before: the dates alone decide.
ALTER TABLE one_to_one_notice ADD COLUMN last_at timestamptz;
GRANT UPDATE (last_at) ON one_to_one_notice TO surveys_notify;

-- The 0205 definition plus the second manager of an opened report who does not hold its 1-2-1: the same letter as a named
-- recipient, no meeting and no task.
CREATE OR REPLACE FUNCTION named_report_recipients(p_since timestamptz)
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
    UNION
    SELECT r.cycle_id, lower(d.work_email), r.released_at
      FROM report r
      JOIN cycle c ON c.id = r.cycle_id AND c.owner_rules AND c.archived_at IS NULL
      JOIN directory d ON d.person_key = r.access_manager2_person
     WHERE r.released_at > p_since AND NOT r.reviewee_left
       AND d.person_key IS DISTINCT FROM r.reviewee_person
       AND d.person_key IS DISTINCT FROM r.access_manager_person
       AND NOT (c.report_check AND one_to_one_leader(true, d.person_key, r.access_manager_person, r.access_manager2_person))
$$;

-- `access_facts` of 0233 with one change: each row of `by_hand` says its ONE reason (`why`): 'self' = the manager wrote
-- themself in, else 'admin' = an administrator of this cycle wrote it, else 'administers' = the manager administers it.
CREATE OR REPLACE FUNCTION access_facts(p_cycle uuid) RETURNS jsonb
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp AS $$
    WITH c AS (SELECT id, status, access_confirmed_by, access_confirmed_person FROM cycle WHERE id = p_cycle),
    person AS (SELECT person_key, min(display_name) AS name FROM directory WHERE person_key IS NOT NULL GROUP BY person_key),
    mail AS (SELECT DISTINCT ON (lower(work_email)) lower(work_email) AS email, display_name AS name, person_key,
                    lower(manager_email) AS manager FROM directory ORDER BY lower(work_email), work_email),
    reviewed AS (SELECT DISTINCT lower(p.reviewee) AS email FROM participant p WHERE p.cycle_id = p_cycle),
    named AS (
        SELECT n.reviewee, n.person_key FROM report_recipient_named n JOIN c ON c.id = n.cycle_id
          JOIN reviewed r ON r.email = n.reviewee WHERE c.status = 'draft'
        UNION
        SELECT x.reviewee, x.person_key FROM report_recipient x JOIN c ON c.id = x.cycle_id
         WHERE c.status <> 'draft' AND x.role = 'named'),
    chosen AS (  -- the managers who receive a report: (person, their key, role)
        SELECT lower(p.reviewee) AS reviewee, b.person_key, p.role FROM participant p JOIN c ON c.id = p.cycle_id
          JOIN manager_recipient_choice m ON m.cycle_id = p.cycle_id AND m.reviewee = lower(p.reviewee)
          JOIN mail b ON b.email = lower(p.reviewer)
         WHERE c.status = 'draft' AND lower(p.reviewer) <> lower(p.reviewee)
           AND ((p.role = 'manager' AND m.open_first) OR (p.role = 'manager2' AND m.open_second))
        UNION
        SELECT x.reviewee, x.person_key, x.role FROM report_recipient x JOIN c ON c.id = x.cycle_id
         WHERE c.status <> 'draft' AND x.role IN ('manager', 'manager2')),
    protected AS (
        SELECT x.person_key FROM cycle_protected_person x WHERE x.cycle_id = p_cycle
        UNION SELECT v.person_key FROM cycle_hr_viewer v, c WHERE v.cycle_id = c.id AND c.status = 'draft'
        UNION SELECT g.person_key FROM directory_grant g, c WHERE g.scope = 'surveys_hr' AND c.status = 'draft')
    SELECT jsonb_build_object(
        'approver', c.access_confirmed_by,
        'approver_email', (SELECT lower(d.work_email) FROM directory d WHERE d.person_key = c.access_confirmed_person
                            ORDER BY d.work_email LIMIT 1),
        'launcher', (SELECT coalesce(m.name, a.actor) FROM cycle_audit a LEFT JOIN mail m ON m.email = lower(a.actor)
                      WHERE a.cycle_id = c.id AND a.action = 'launch' ORDER BY a.id DESC LIMIT 1),
        'hr', coalesce((SELECT jsonb_agg(jsonb_build_object('key', v.person_key, 'name', coalesce(p.name, v.person_key),
                              'self', coalesce(m.person_key = v.person_key, false)) ORDER BY p.name, v.person_key)
                          FROM cycle_hr_viewer v LEFT JOIN person p ON p.person_key = v.person_key
                          LEFT JOIN mail m ON m.email = lower(v.added_by) WHERE v.cycle_id = c.id), '[]'),
        'named', coalesce((SELECT jsonb_agg(jsonb_build_object('name', coalesce(p.name, g.person_key), 'n', g.n,
                              'about', CASE WHEN g.n = 1 THEN coalesce(m.name, g.one) END) ORDER BY p.name, g.person_key)
                          FROM (SELECT person_key, count(*) AS n, min(reviewee) AS one FROM named GROUP BY person_key) g
                          LEFT JOIN person p ON p.person_key = g.person_key
                          LEFT JOIN mail m ON m.email = g.one), '[]'),
        'changed', coalesce((SELECT jsonb_agg(jsonb_build_object('person', coalesce(e.name, m.reviewee),
                              'manager', coalesce(p.name, m.person_key), 'second', m.role = 'manager2',
                              'directory', coalesce(boss.name, e.manager, '-')) ORDER BY e.name, m.role, p.name)
                          FROM chosen m LEFT JOIN mail e ON e.email = m.reviewee
                          LEFT JOIN mail boss ON boss.email = e.manager
                          LEFT JOIN person p ON p.person_key = m.person_key
                         WHERE m.role = 'manager2' OR m.person_key IS DISTINCT FROM boss.person_key), '[]'),
        -- 0233: a manager row that follows the directory only because of what was written by hand on the page of people
        -- (0151): the reviewed person was added by hand (the adder administers this cycle, or names themself), or their
        -- manager was corrected (the one who corrected, or the manager, administers this cycle)
        'by_hand', coalesce((SELECT jsonb_agg(jsonb_build_object('person', coalesce(e.name, h.reviewee),
                              'manager', coalesce(p.name, h.person_key),
                              'why', (ARRAY['self', 'admin', 'administers'])[h.why]) ORDER BY e.name, p.name)
                          FROM (SELECT u.reviewee, u.person_key, min(u.why) AS why FROM (
                                SELECT m.reviewee, m.person_key,
                                       CASE WHEN a.person_key = m.person_key THEN 1 ELSE 2 END AS why
                                  FROM chosen m JOIN manual_person x ON x.work_email = m.reviewee AND x.joined_at IS NULL
                                       AND x.manager_key = m.person_key
                                  LEFT JOIN mail a ON a.email = x.added_by
                                 WHERE m.role = 'manager'
                                   AND (a.person_key = m.person_key OR administers(x.added_by, c.id))
                                UNION ALL
                                SELECT m.reviewee, m.person_key,
                                       CASE WHEN EXISTS (SELECT 1 FROM mail s WHERE s.email = lower(x.set_by)
                                                            AND s.person_key = m.person_key) THEN 1
                                            WHEN administers(x.set_by, c.id) THEN 2 ELSE 3 END
                                  FROM chosen m JOIN mail r ON r.email = m.reviewee
                                  JOIN manager_correction x ON x.person_key = r.person_key AND x.manager_key = m.person_key
                                 WHERE m.role = 'manager'
                                   AND (administers(x.set_by, c.id) OR EXISTS (SELECT 1 FROM mail b
                                            WHERE b.person_key = m.person_key AND administers(b.email, c.id)))) u
                                GROUP BY u.reviewee, u.person_key) h
                          LEFT JOIN mail e ON e.email = h.reviewee
                          LEFT JOIN person p ON p.person_key = h.person_key), '[]'),
        'exceptions', coalesce((SELECT jsonb_agg(jsonb_build_object('person', e.name, 'manager', coalesce(b.name, lower(p.reviewer)))
                              ORDER BY e.name, b.name)
                          FROM participant p JOIN mail e ON e.email = lower(p.reviewee)
                          LEFT JOIN mail b ON b.email = lower(p.reviewer)
                          LEFT JOIN mail boss ON boss.email = e.manager
                         WHERE p.cycle_id = c.id AND p.role = 'manager' AND lower(p.reviewer) <> lower(p.reviewee)
                           AND e.person_key IN (SELECT person_key FROM protected)
                           AND lower(p.reviewer) IS DISTINCT FROM e.manager
                           AND (b.person_key IS NULL OR b.person_key IS DISTINCT FROM boss.person_key)), '[]'))
      FROM c
$$;
