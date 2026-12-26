-- Migration 0241 (nobody corrects their own manager; who stands above a person in a cycle). No BEGIN/COMMIT (the applier
-- wraps the file).
--
-- An administrator who took away their own manager could then approve their own list of colleagues.

-- Must somebody else approve this person's own list in this cycle? The 0150 rule (a named approver, a manager in the
-- directory), and also a manager this cycle names for them. A manager who is gone from the directory decides nothing.
CREATE FUNCTION own_list_needs_another(p_cycle uuid, p_person text) RETURNS boolean LANGUAGE sql STABLE
    SET search_path = pg_catalog, public, pg_temp AS $$
    SELECT EXISTS (SELECT 1 FROM cycle c WHERE c.id = p_cycle AND own_peers_need_another(c.reviewer_mode, p_person))
        OR EXISTS (SELECT 1 FROM participant m JOIN directory b ON lower(b.work_email) = lower(m.reviewer)
                    WHERE m.cycle_id = p_cycle AND m.role IN ('manager', 'manager2')
                      AND lower(m.reviewee) = lower(p_person) AND lower(m.reviewer) <> lower(p_person))
$$;
REVOKE ALL ON FUNCTION own_list_needs_another(uuid, text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION own_list_needs_another(uuid, text) TO surveys_web;

-- `correct_manager` answers 'own_row'; the undo has no code to answer with. And `approve_peer_list`:
--   * the rights come before anything about the person: whoever sees only some of the lists gets 'denied' both for a person
--     who is not reviewed here and for one whose list is not theirs; an administrator of the cycle and HR, who see every
--     list, still get 'status';
--   * the own list follows `own_list_needs_another`.
DO $$
DECLARE
    pair record;
    def text;
    newdef text;
BEGIN
    FOR pair IN SELECT * FROM (VALUES
        ('correct_manager', 'IF wanted <> '''' THEN',
         'IF lower(trim(p_actor)) = lower(trim(p_person)) THEN RETURN ''own_row''; END IF;' || E'\n    IF wanted <> '''' THEN'),
        ('undo_manager_correction', 'PERFORM directory_change_lock();',
         'PERFORM directory_change_lock();' || E'\n    IF lower(trim(p_actor)) = lower(trim(p_person)) THEN\n        '
         || 'RAISE EXCEPTION ''nobody corrects their own manager'';' || E'\n    END IF;'),
        ('approve_peer_list', E'q.cycle_id = p_cycle)\n       OR NOT EXISTS (SELECT 1 FROM participant s WHERE '
         || 's.cycle_id = p_cycle AND s.role = ''self'' AND lower(s.reviewee) = who) THEN', 'q.cycle_id = p_cycle) THEN'),
        ('approve_peer_list', 'IF as_role IS NULL OR (NOT is_admin AND NOT is_hr AND NOT c.peers_open)',
         'IF as_role IS NULL OR (NOT is_admin AND NOT is_hr AND NOT (c.peers_open AND EXISTS (SELECT 1 FROM participant s '
         || 'WHERE s.cycle_id = p_cycle AND s.role = ''self'' AND lower(s.reviewee) = who)))'),
        ('approve_peer_list', 'own_peers_need_another(c.reviewer_mode, me)', 'own_list_needs_another(p_cycle, me)'),
        ('approve_peer_list', E'RETURN ''denied'';\n    END IF;',
         E'RETURN ''denied'';\n    END IF;\n    IF NOT EXISTS (SELECT 1 FROM participant s WHERE s.cycle_id = p_cycle '
         || E'AND s.role = ''self'' AND lower(s.reviewee) = who) THEN\n        RETURN ''status'';\n    END IF;'))
        AS v(fn, old, new)
    LOOP
        SELECT pg_get_functiondef(p.oid) INTO def FROM pg_proc p
         WHERE p.proname = pair.fn AND p.pronamespace = 'public'::regnamespace;
        newdef := replace(def, pair.old, pair.new);
        IF def IS NULL OR newdef = def THEN
            RAISE EXCEPTION '% has an unexpected shape: %', pair.fn, pair.old;
        END IF;
        EXECUTE newdef;
    END LOOP;
END $$;
