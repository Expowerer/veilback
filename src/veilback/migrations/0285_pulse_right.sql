-- Migration 0285 (Pulse is administered by its own right). No BEGIN/COMMIT (the applier wraps the file).
--
-- `surveys_pulse` creates, launches and manages pulse waves; `surveys_admin` does the same for 360 cycles and nothing of
-- the pulse any more. Whoever held `surveys_admin` when this migration ran keeps both: they are written down here, because
-- the grants are a copy of the host's and a row added to `directory_grant` would be gone at the next sync. The carried
-- pulse right lasts as long as `surveys_admin` does; an operator ends it earlier by deleting the person's row.
CREATE TABLE pulse_admin_carried (person_key text PRIMARY KEY);
INSERT INTO pulse_admin_carried (person_key)
    SELECT DISTINCT person_key FROM directory_grant WHERE scope = 'surveys_admin' AND person_key IS NOT NULL;
GRANT SELECT ON pulse_admin_carried TO surveys_web;

CREATE FUNCTION pulse_right(p_person text) RETURNS boolean LANGUAGE sql STABLE SECURITY DEFINER
    SET search_path = pg_catalog, public, pg_temp AS $$
    SELECT EXISTS (SELECT 1 FROM directory_grant g JOIN directory d ON d.person_key = g.person_key
                    WHERE d.person_key = p_person
                      AND (g.scope = 'surveys_pulse' OR (g.scope = 'surveys_admin'
                           AND EXISTS (SELECT 1 FROM pulse_admin_carried c WHERE c.person_key = p_person))))
$$;

-- The administrator right that counts for this cycle: by its kind.
CREATE FUNCTION cycle_right(p_person text, p_cycle uuid) RETURNS boolean LANGUAGE sql STABLE SECURITY DEFINER
    SET search_path = pg_catalog, public, pg_temp AS $$
    SELECT CASE WHEN EXISTS (SELECT 1 FROM cycle c WHERE c.id = p_cycle AND c.kind = 'pulse')
                THEN pulse_right(p_person) ELSE cycle_admin_right(p_person) END
$$;
REVOKE ALL ON FUNCTION pulse_right(text), cycle_right(text, uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION pulse_right(text), cycle_right(text, uuid) TO surveys_web;

-- Who administers a cycle (0207) asks for the right of its kind. Deadline moves and the administrators' letters take a
-- holder of either right, then `administers` decides. U3: neither right goes together with a key holder's seat.
DO $$
DECLARE
    pair record;
    def text;
    newdef text;
    either constant text := 'scope IN (''surveys_admin'', ''surveys_pulse'')';
BEGIN
    FOR pair IN SELECT fn, 'cycle_admin_right\((\w+(\.\w+)?)\)' AS old, 'cycle_right(\1, p_cycle)' AS new
                  FROM unnest(ARRAY['administers(text,uuid)', 'cycle_without_administrator(uuid)',
                                    'may_manage_cycle_admins(text,uuid)', 'add_cycle_admin(uuid,text,text)',
                                    'remove_cycle_admin(uuid,text,text)', 'take_over_cycle(uuid,text)']) AS fn
        UNION ALL
        SELECT fn, 'scope = ''surveys_admin''', either
          FROM unnest(ARRAY['may_move_deadline(text,uuid)', 'cycle_admin_recipients()', 'cycle_holder_not_admin()',
                            'directory_grant_no_admin_for_open_holder()', 'real_run_launch_check()']) AS fn
    LOOP
        SELECT pg_get_functiondef(pair.fn::regprocedure) INTO def;
        newdef := regexp_replace(def, pair.old, pair.new, 'g');
        IF newdef = def THEN
            RAISE EXCEPTION '% has an unexpected shape', pair.fn;
        END IF;
        EXECUTE newdef;
    END LOOP;
END $$;
