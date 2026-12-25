-- Migration 0207 (an administrator sees only their own cycles). No BEGIN/COMMIT (the applier wraps the file).
--
-- The administrator right still lets a person create cycles. It shows and manages only the cycles that person created or
-- was added to: `administers(actor, cycle)` is the one rule, asked by the web app and by the mail job.
--
-- A cycle with NO row in `cycle_admin` (launched or drafted before this migration: who created it was never recorded) is
-- open to every administrator until one of them takes it over. A cycle whose rows name nobody who still holds the right has
-- no administrator: any administrator may take it over, and HR may name one.
ALTER TABLE cycle ADD COLUMN created_by text;   -- person_key of the creator; NULL = not recorded
-- view_as.cycle is `SELECT *`, expanded when the view was made: repeat it after adding a column (see 0061).
CREATE OR REPLACE VIEW view_as.cycle AS SELECT * FROM public.cycle;

CREATE TABLE cycle_admin (
    cycle_id   uuid NOT NULL REFERENCES cycle (id) ON DELETE CASCADE,
    person_key text NOT NULL,
    owner      boolean NOT NULL DEFAULT false,   -- may add and remove the others
    added_by   text NOT NULL,                    -- address of who added the row; '' = the creation itself
    added_at   timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (cycle_id, person_key)
);
CREATE UNIQUE INDEX cycle_admin_one_owner ON cycle_admin (cycle_id) WHERE owner;
GRANT SELECT ON cycle_admin TO surveys_web;      -- written only by the functions below

-- The administrator right of a person counts today (the rule of the app's get_scopes: a grant, and still in the directory).
CREATE FUNCTION cycle_admin_right(p_person text) RETURNS boolean LANGUAGE sql STABLE SECURITY DEFINER
    SET search_path = pg_catalog, public, pg_temp AS $$
    SELECT EXISTS (SELECT 1 FROM directory_grant g JOIN directory d ON d.person_key = g.person_key
                    WHERE g.scope = 'surveys_admin' AND d.person_key = p_person)
$$;

CREATE FUNCTION administers(p_actor text, p_cycle uuid) RETURNS boolean LANGUAGE sql STABLE SECURITY DEFINER
    SET search_path = pg_catalog, public, pg_temp AS $$
    SELECT EXISTS (
        SELECT 1 FROM cycle c, directory d
         WHERE c.id = p_cycle AND lower(d.work_email) = lower(p_actor) AND cycle_admin_right(d.person_key)
           AND (NOT EXISTS (SELECT 1 FROM cycle_admin a WHERE a.cycle_id = c.id)
                OR EXISTS (SELECT 1 FROM cycle_admin a WHERE a.cycle_id = c.id AND a.person_key = d.person_key)))
$$;

-- Rows exist and none of them holds the right today.
CREATE FUNCTION cycle_without_administrator(p_cycle uuid) RETURNS boolean LANGUAGE sql STABLE SECURITY DEFINER
    SET search_path = pg_catalog, public, pg_temp AS $$
    SELECT EXISTS (SELECT 1 FROM cycle_admin a WHERE a.cycle_id = p_cycle)
       AND NOT EXISTS (SELECT 1 FROM cycle_admin a WHERE a.cycle_id = p_cycle AND cycle_admin_right(a.person_key))
$$;

-- Who may add and remove: the owner while they hold the right; HR when no owner holds it (they left or lost the right).
CREATE FUNCTION may_manage_cycle_admins(p_actor text, p_cycle uuid) RETURNS boolean LANGUAGE sql STABLE SECURITY DEFINER
    SET search_path = pg_catalog, public, pg_temp AS $$
    SELECT EXISTS (SELECT 1 FROM cycle_admin a JOIN directory d ON d.person_key = a.person_key
                    WHERE a.cycle_id = p_cycle AND a.owner AND lower(d.work_email) = lower(p_actor)
                      AND cycle_admin_right(a.person_key))
        OR (EXISTS (SELECT 1 FROM cycle_admin a WHERE a.cycle_id = p_cycle)
            AND NOT EXISTS (SELECT 1 FROM cycle_admin a WHERE a.cycle_id = p_cycle AND a.owner AND cycle_admin_right(a.person_key))
            AND EXISTS (SELECT 1 FROM directory_grant g JOIN directory d ON d.person_key = g.person_key
                         WHERE g.scope = 'surveys_hr' AND lower(d.work_email) = lower(p_actor)))
$$;

-- 'ok' | 'not_allowed' | 'no_right' (the person does not hold the administrator right: nobody gets a right here) | 'already'
CREATE FUNCTION add_cycle_admin(p_cycle uuid, p_actor text, p_person text) RETURNS text
    LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp AS $$
BEGIN
    PERFORM 1 FROM cycle WHERE id = p_cycle FOR UPDATE;
    IF NOT FOUND OR NOT may_manage_cycle_admins(p_actor, p_cycle) THEN RETURN 'not_allowed'; END IF;
    IF NOT cycle_admin_right(p_person) THEN RETURN 'no_right'; END IF;
    INSERT INTO cycle_admin (cycle_id, person_key, added_by) VALUES (p_cycle, p_person, lower(p_actor))
        ON CONFLICT DO NOTHING;
    IF NOT FOUND THEN RETURN 'already'; END IF;
    INSERT INTO cycle_change (cycle_id, action, actor, detail) VALUES (p_cycle, 'admin_add', p_actor, p_person);
    RETURN 'ok';
END $$;

-- 'ok' | 'not_allowed' | 'not_found' | 'last' (somebody who holds the right has to stay)
CREATE FUNCTION remove_cycle_admin(p_cycle uuid, p_actor text, p_person text) RETURNS text
    LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp AS $$
DECLARE
    was_owner boolean;
BEGIN
    PERFORM 1 FROM cycle WHERE id = p_cycle FOR UPDATE;
    IF NOT FOUND OR NOT may_manage_cycle_admins(p_actor, p_cycle) THEN RETURN 'not_allowed'; END IF;
    IF NOT EXISTS (SELECT 1 FROM cycle_admin WHERE cycle_id = p_cycle AND person_key = p_person) THEN RETURN 'not_found'; END IF;
    IF NOT EXISTS (SELECT 1 FROM cycle_admin a WHERE a.cycle_id = p_cycle AND a.person_key <> p_person
                      AND cycle_admin_right(a.person_key)) THEN
        RETURN 'last';
    END IF;
    DELETE FROM cycle_admin WHERE cycle_id = p_cycle AND person_key = p_person RETURNING owner INTO was_owner;
    IF was_owner THEN   -- the one who was added first and still holds the right takes the owner's place
        UPDATE cycle_admin SET owner = true WHERE cycle_id = p_cycle AND person_key = (
            SELECT a.person_key FROM cycle_admin a WHERE a.cycle_id = p_cycle AND cycle_admin_right(a.person_key)
             ORDER BY a.added_at, a.person_key LIMIT 1);
    END IF;
    INSERT INTO cycle_change (cycle_id, action, actor, detail) VALUES (p_cycle, 'admin_remove', p_actor, p_person);
    RETURN 'ok';
END $$;

-- An administrator takes over a cycle that nobody was recorded for, or that has no administrator. The old rows stay (and
-- are shown on the cycle's page): their people administer it again when the right comes back. 'ok' | 'not_allowed' (also:
-- it has one).
CREATE FUNCTION take_over_cycle(p_cycle uuid, p_actor text) RETURNS text
    LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp AS $$
DECLARE
    k text;
BEGIN
    PERFORM 1 FROM cycle WHERE id = p_cycle FOR UPDATE;
    IF NOT FOUND THEN RETURN 'not_allowed'; END IF;
    SELECT d.person_key INTO k FROM directory d
     WHERE lower(d.work_email) = lower(p_actor) AND cycle_admin_right(d.person_key);
    IF k IS NULL OR EXISTS (SELECT 1 FROM cycle_admin a WHERE a.cycle_id = p_cycle AND cycle_admin_right(a.person_key)) THEN
        RETURN 'not_allowed';
    END IF;
    UPDATE cycle_admin SET owner = false WHERE cycle_id = p_cycle AND owner;
    INSERT INTO cycle_admin (cycle_id, person_key, owner, added_by) VALUES (p_cycle, k, true, lower(p_actor))
        ON CONFLICT (cycle_id, person_key) DO UPDATE SET owner = true;
    INSERT INTO cycle_change (cycle_id, action, actor, detail) VALUES (p_cycle, 'admin_take', p_actor, k);
    RETURN 'ok';
END $$;

-- The creator is the first administrator, and the owner. `created_by` is fixed once the cycle exists.
CREATE FUNCTION cycle_creator_administers() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER
    SET search_path = pg_catalog, public, pg_temp AS $$
BEGIN
    IF TG_OP = 'INSERT' THEN
        IF NEW.created_by IS NOT NULL THEN
            INSERT INTO cycle_admin (cycle_id, person_key, owner, added_by) VALUES (NEW.id, NEW.created_by, true, '');
        END IF;
    ELSIF NEW.created_by IS DISTINCT FROM OLD.created_by THEN
        RAISE EXCEPTION 'the creator of a cycle is fixed';
    END IF;
    RETURN NULL;
END $$;
CREATE TRIGGER cycle_creator_administers AFTER INSERT OR UPDATE OF created_by ON cycle
    FOR EACH ROW EXECUTE FUNCTION cycle_creator_administers();

-- From now on the web app creates no cycle without its creator. Not a definer function: `current_user` has to be the role
-- that writes.
CREATE FUNCTION cycle_has_creator() RETURNS trigger LANGUAGE plpgsql
    SET search_path = pg_catalog, public, pg_temp AS $$
BEGIN
    IF current_user = 'surveys_web' AND NEW.created_by IS NULL THEN
        RAISE EXCEPTION 'a cycle is created by a person of the directory';
    END IF;
    RETURN NEW;
END $$;
REVOKE ALL ON FUNCTION cycle_has_creator() FROM PUBLIC;
CREATE TRIGGER cycle_has_creator BEFORE INSERT ON cycle FOR EACH ROW EXECUTE FUNCTION cycle_has_creator();

-- The administrators' letter (0140) goes to the administrators of that cycle only; where nobody holds the right any
-- more, to the people with the HR right.
CREATE FUNCTION cycle_admin_recipients(p_cycle uuid) RETURNS TABLE (email text) LANGUAGE sql STABLE SECURITY DEFINER
    SET search_path = pg_catalog, public, pg_temp AS $$
    SELECT r.email FROM cycle_admin_recipients() r WHERE administers(r.email, p_cycle)
    UNION
    SELECT lower(d.work_email) FROM directory_grant g JOIN directory d ON d.person_key = g.person_key
     WHERE g.scope = 'surveys_hr' AND d.work_email IS NOT NULL AND cycle_without_administrator(p_cycle)
$$;

REVOKE ALL ON FUNCTION cycle_admin_right(text), administers(text, uuid), cycle_without_administrator(uuid),
    may_manage_cycle_admins(text, uuid), add_cycle_admin(uuid, text, text), remove_cycle_admin(uuid, text, text),
    take_over_cycle(uuid, text), cycle_creator_administers(), cycle_admin_recipients(uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION cycle_admin_right(text), administers(text, uuid), cycle_without_administrator(uuid),
    may_manage_cycle_admins(text, uuid), add_cycle_admin(uuid, text, text), remove_cycle_admin(uuid, text, text),
    take_over_cycle(uuid, text) TO surveys_web;
GRANT EXECUTE ON FUNCTION cycle_admin_recipients(uuid) TO surveys_notify;
