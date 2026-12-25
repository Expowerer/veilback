-- Migration 0121 (the 1-2-1 after a 360 review). No BEGIN/COMMIT (the applier wraps the file).
--
-- Only cycles with the check step (0120). The manager who may open a report adds a link to the summary of the meeting;
-- the person confirms that it took place, once their own report is open to them. Both are written only by the two
-- functions below, which look the signed-in address up as a person.
CREATE TABLE one_to_one (
    cycle_id     uuid NOT NULL,
    reviewee     text NOT NULL,
    link         text CHECK (length(link) <= 500 AND link ~* '^https?://[^[:space:]]+$'),
    link_by      text,  -- person key of the manager who added it last
    link_at      timestamptz,
    confirmed_at timestamptz,
    PRIMARY KEY (cycle_id, reviewee),
    CHECK ((link IS NULL) = (link_at IS NULL)),
    FOREIGN KEY (cycle_id, reviewee) REFERENCES report (cycle_id, reviewee) ON DELETE CASCADE
);
GRANT SELECT ON one_to_one TO surveys_web;

-- The letters to one manager about one cycle. `sent_on` = the first one, `last_on` = the latest (a report marked on a later
-- day brings one more). The term of each report counts from `sent_on` or its own mark, whichever is later. Written by the
-- mail job only.
CREATE TABLE one_to_one_notice (
    cycle_id    uuid NOT NULL REFERENCES cycle (id) ON DELETE CASCADE,
    person_key  text NOT NULL,
    sent_on     date NOT NULL,
    last_on     date NOT NULL,
    reminded_on date,
    PRIMARY KEY (cycle_id, person_key)
);
GRANT SELECT ON one_to_one_notice TO surveys_web;
GRANT SELECT, INSERT, DELETE, UPDATE (last_on, reminded_on) ON one_to_one_notice TO surveys_notify;
GRANT SELECT (cycle_id), DELETE ON one_to_one_notice TO surveys_retention;

-- 'manager' | 'reviewee' | NULL (no right: the same answer as for a report that does not exist). The person has nothing to
-- confirm when no manager of the report is left to hold the meeting and none has added a link.
CREATE FUNCTION one_to_one_relation(p_actor text, p_cycle uuid, p_reviewee text) RETURNS text
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp AS $$
    SELECT CASE WHEN me.person_key = r.reviewee_person THEN CASE WHEN r.released_at IS NOT NULL AND (
                    EXISTS (SELECT 1 FROM directory m WHERE m.person_key IN (r.access_manager_person, r.access_manager2_person))
                    OR EXISTS (SELECT 1 FROM one_to_one o WHERE (o.cycle_id, o.reviewee) = (r.cycle_id, r.reviewee) AND o.link IS NOT NULL))
                    THEN 'reviewee' END
                WHEN me.person_key IN (r.access_manager_person, r.access_manager2_person) THEN 'manager' END
      FROM report r JOIN cycle c ON c.id = r.cycle_id
      JOIN directory me ON lower(me.work_email) = lower(p_actor)
     WHERE c.archived_at IS NULL AND c.report_check AND c.status IN ('closed', 'released')
       AND r.cycle_id = p_cycle AND lower(r.reviewee) = lower(p_reviewee)
       AND r.checked_at IS NOT NULL AND NOT r.reviewee_left
       AND EXISTS (SELECT 1 FROM directory d WHERE d.person_key = r.reviewee_person)
     LIMIT 1
$$;

CREATE FUNCTION one_to_one_link(p_actor text, p_cycle uuid, p_reviewee text, p_link text) RETURNS boolean
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp AS $$
BEGIN
    IF one_to_one_relation(p_actor, p_cycle, p_reviewee) IS DISTINCT FROM 'manager' OR p_link IS NULL THEN
        RETURN false;
    END IF;
    INSERT INTO one_to_one (cycle_id, reviewee, link, link_by, link_at)
    SELECT r.cycle_id, r.reviewee, p_link, (SELECT d.person_key FROM directory d WHERE lower(d.work_email) = lower(p_actor)), now()
      FROM report r WHERE r.cycle_id = p_cycle AND lower(r.reviewee) = lower(p_reviewee)
    ON CONFLICT (cycle_id, reviewee) DO UPDATE SET link = EXCLUDED.link, link_by = EXCLUDED.link_by, link_at = EXCLUDED.link_at;
    INSERT INTO cycle_audit (cycle_id, action, actor, detail) VALUES (p_cycle, 'one_to_one', lower(p_actor), 'link');
    RETURN true;
END $$;

CREATE FUNCTION one_to_one_confirm(p_actor text, p_cycle uuid, p_reviewee text) RETURNS boolean
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp AS $$
BEGIN
    IF one_to_one_relation(p_actor, p_cycle, p_reviewee) IS DISTINCT FROM 'reviewee' THEN
        RETURN false;
    END IF;
    INSERT INTO one_to_one (cycle_id, reviewee, confirmed_at)
    SELECT r.cycle_id, r.reviewee, now() FROM report r WHERE r.cycle_id = p_cycle AND lower(r.reviewee) = lower(p_reviewee)
    ON CONFLICT (cycle_id, reviewee) DO UPDATE SET confirmed_at = now() WHERE one_to_one.confirmed_at IS NULL;
    IF FOUND THEN  -- a second click changes nothing
        INSERT INTO cycle_audit (cycle_id, action, actor, detail) VALUES (p_cycle, 'one_to_one', lower(p_actor), 'confirmed');
    END IF;
    RETURN true;
END $$;
REVOKE ALL ON FUNCTION one_to_one_relation(text, uuid, text), one_to_one_link(text, uuid, text, text),
    one_to_one_confirm(text, uuid, text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION one_to_one_relation(text, uuid, text), one_to_one_link(text, uuid, text, text),
    one_to_one_confirm(text, uuid, text) TO surveys_web;

-- The mail job: which managers have a report to talk about, and whether a link is there. Never the link itself, never
-- a figure, never the description.
GRANT SELECT (checked_at, access_manager_person, access_manager2_person) ON report TO surveys_notify;
GRANT SELECT (cycle_id, reviewee, link_at) ON one_to_one TO surveys_notify;

DO $$
DECLARE
    spec record;
    def text;
    newdef text;
BEGIN
    FOR spec IN SELECT * FROM (VALUES
        ('cycle_audit', 'cycle_audit_action_check', ', ''one_to_one''::text'),
        ('notify_outbox', 'notify_outbox_kind_check', ', ''one_to_one''::text, ''one_to_one_late''::text')) AS t(tab, con, added)
    LOOP
        SELECT pg_get_constraintdef(oid) INTO def FROM pg_constraint
         WHERE conname = spec.con AND conrelid = spec.tab::regclass;
        newdef := regexp_replace(def, '\]\)\)\)\s*$', spec.added || '])))');
        IF def IS NULL OR newdef = def THEN
            RAISE EXCEPTION '% has an unexpected shape: %', spec.con, def;
        END IF;
        EXECUTE format('ALTER TABLE %I DROP CONSTRAINT %I', spec.tab, spec.con);
        EXECUTE format('ALTER TABLE %I ADD CONSTRAINT %I ', spec.tab, spec.con) || newdef;
    END LOOP;
END $$;
