-- Migration 0193 (the recipients get a report when it is opened to the person). No BEGIN/COMMIT (the applier wraps the file).
--
-- With `owner_rules` the mark "checked" opens nothing: the managers are written when the report is opened. No
-- description and no changed score in such a cycle.

CREATE OR REPLACE FUNCTION report_check_recipients() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER
    SET search_path = pg_catalog, public, pg_temp AS $$
DECLARE
    found record;
    rules record;
BEGIN
    IF NEW.reviewee_person IS NULL THEN
        SELECT d.person_key INTO NEW.reviewee_person FROM directory d
          JOIN cycle_reviewee_person p ON p.cycle_id = NEW.cycle_id AND p.person_key = d.person_key
         WHERE lower(d.work_email) = lower(NEW.reviewee) ORDER BY d.work_email LIMIT 1;
    END IF;
    NEW.reviewee_left := NEW.reviewee_person IS NULL
                         OR NOT EXISTS (SELECT 1 FROM directory d WHERE d.person_key = NEW.reviewee_person);
    NEW.access_manager := NULL;
    NEW.access_manager_person := NULL;
    NEW.access_manager2 := NULL;
    NEW.access_manager2_person := NULL;
    IF NEW.reviewee_left THEN
        RETURN NEW;
    END IF;
    SELECT c.owner_rules INTO rules FROM cycle c WHERE c.id = NEW.cycle_id;
    IF rules.owner_rules AND NEW.released_at IS NULL THEN
        RETURN NEW;
    END IF;
    FOR found IN
        SELECT DISTINCT ON (x.role) x.role, x.person_key, lower(d.work_email) AS email
          FROM report_recipient x JOIN directory d ON d.person_key = x.person_key
         WHERE x.cycle_id = NEW.cycle_id AND x.reviewee = lower(NEW.reviewee) AND x.role IN ('manager', 'manager2')
         ORDER BY x.role, d.work_email
    LOOP
        IF found.role = 'manager' THEN
            NEW.access_manager := found.email;
            NEW.access_manager_person := found.person_key;
        ELSE
            NEW.access_manager2 := found.email;
            NEW.access_manager2_person := found.person_key;
        END IF;
    END LOOP;
    RETURN NEW;
END $$;

CREATE OR REPLACE FUNCTION report_check_guard() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER
    SET search_path = pg_catalog, public, pg_temp AS $$
DECLARE
    steps boolean;
    owner boolean;
    cycle_status text;
    rescored boolean := NEW.calibrated IS DISTINCT FROM OLD.calibrated
                        OR NEW.calibration_reason IS DISTINCT FROM OLD.calibration_reason;
    marked boolean := NEW.checked_at IS DISTINCT FROM OLD.checked_at OR NEW.checked_by IS DISTINCT FROM OLD.checked_by;
    written boolean := NEW.summary IS DISTINCT FROM OLD.summary;
    opened boolean := OLD.released_at IS NULL AND NEW.released_at IS NOT NULL;
BEGIN
    IF NOT (rescored OR marked OR written OR opened) THEN
        RETURN NEW;
    END IF;
    SELECT c.report_check, c.owner_rules, c.status INTO steps, owner, cycle_status FROM cycle c WHERE c.id = NEW.cycle_id;
    IF NOT coalesce(steps, false) THEN
        IF marked OR written THEN
            RAISE EXCEPTION 'the reports of this cycle have no check step';
        END IF;
        RETURN NEW;
    END IF;
    IF owner AND (rescored OR (written AND NEW.summary IS NOT NULL)) THEN
        RAISE EXCEPTION 'nobody changes a score or writes into a report of this cycle';
    END IF;
    IF opened AND (OLD.checked_at IS NULL OR marked OR written) THEN
        RAISE EXCEPTION 'only a checked report is opened to the person';
    END IF;
    IF rescored AND OLD.released_at IS NULL AND OLD.checked_at IS NOT NULL THEN  -- a changed score is checked again
        NEW.checked_at := NULL;
        NEW.checked_by := NULL;
        marked := true;
    END IF;
    IF NOT (marked OR written) THEN
        RETURN NEW;
    END IF;
    IF OLD.released_at IS NOT NULL OR cycle_status IS DISTINCT FROM 'closed' THEN
        RAISE EXCEPTION 'the person already has this report: its mark and description are final';
    END IF;
    IF written AND OLD.checked_at IS NOT NULL THEN
        RAISE EXCEPTION 'the description changes only before the report is marked as checked';
    END IF;
    IF NEW.checked_at IS NOT NULL AND OLD.checked_at IS NOT NULL THEN
        RAISE EXCEPTION 'this report is already marked as checked';
    END IF;
    IF NEW.checked_at IS NOT NULL
       AND (lower(NEW.checked_by) = lower(NEW.reviewee)
            OR NOT EXISTS (SELECT 1 FROM directory d WHERE lower(d.work_email) = lower(NEW.checked_by)
                              AND d.person_key IS NOT NULL AND d.person_key IS DISTINCT FROM OLD.reviewee_person)) THEN
        RAISE EXCEPTION 'nobody checks the report about themselves';
    END IF;
    IF NEW.checked_at IS NULL THEN  -- back to HR only: no trace of who could open it
        NEW.access_manager := NULL;
        NEW.access_manager_person := NULL;
        NEW.access_manager2 := NULL;
        NEW.access_manager2_person := NULL;
    END IF;
    RETURN NEW;
END $$;

-- The facts the launch card shows and the letter to the approver says: no score; a reviewed person is named only where a
-- named person receives exactly one report, where the manager row of a protected person is not their manager of the
-- directory, and where a manager who receives the report is not their direct manager of the directory (every second
-- manager, who is always set by hand). A draft is read from the choices, a launched cycle from what the launch wrote.
CREATE FUNCTION access_facts(p_cycle uuid) RETURNS jsonb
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
REVOKE ALL ON FUNCTION access_facts(uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION access_facts(uuid) TO surveys_web, surveys_notify;

