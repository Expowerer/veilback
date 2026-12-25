-- Migration 0181 (names of an earlier cycle's peers are shown only to who knew them). No BEGIN/COMMIT (the applier wraps
-- the file).
--
-- A list proposed from the last cycle, or copied with a cycle, names the anonymous group of a report that is already read.
-- Until somebody confirms or changes it for the new cycle, it is shown to the people who had it in their hands then: the
-- person, who entered it, who approved it (and to admins, who see every list). The peers an admin assigned were never shown
-- to the person: such a list is not proposed at all, and a copied one goes when the draft stops being an «admin» one.

-- NULL = not from an earlier cycle.
ALTER TABLE peer_list ADD COLUMN names_known_to text[];
GRANT INSERT (names_known_to) ON peer_list TO surveys_web;

CREATE FUNCTION peer_names_known(p_cycle uuid, p_reviewee text) RETURNS text[] LANGUAGE sql STABLE
    SET search_path = pg_catalog, public, pg_temp AS $$
    SELECT CASE WHEN c.reviewer_mode = 'admin' THEN '{}'::text[]
                WHEN l.names_known_to IS NOT NULL AND l.entered_at IS NULL THEN l.names_known_to  -- never confirmed there either
                ELSE (SELECT array_agg(DISTINCT x) FROM (
                          SELECT unnest(ARRAY[lower(p_reviewee), l.entered_by, l.approved_by]) AS x
                          UNION ALL SELECT lower(p.nominated_by) FROM participant p
                           WHERE p.cycle_id = c.id AND p.role = 'peer' AND p.approved
                             AND lower(p.reviewee) = lower(p_reviewee)) k WHERE x IS NOT NULL) END
      FROM cycle c LEFT JOIN peer_list l ON l.cycle_id = c.id AND l.reviewee = lower(p_reviewee)
     WHERE c.id = p_cycle
$$;
REVOKE ALL ON FUNCTION peer_names_known(uuid, text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION peer_names_known(uuid, text) TO surveys_web;

CREATE FUNCTION cycle_drop_unknown_peers() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER
    SET search_path = pg_catalog, public, pg_temp AS $$
DECLARE
    who text[];
BEGIN
    SELECT array_agg(l.reviewee) INTO who FROM peer_list l
     WHERE l.cycle_id = NEW.id AND NOT (l.reviewee = ANY (l.names_known_to));  -- NULL is no match
    IF who IS NOT NULL THEN
        DELETE FROM participant p WHERE p.cycle_id = NEW.id AND p.role = 'peer' AND lower(p.reviewee) = ANY (who);
        DELETE FROM peer_list l WHERE l.cycle_id = NEW.id AND l.reviewee = ANY (who);
        INSERT INTO cycle_audit (cycle_id, action, actor, detail) VALUES (NEW.id, 'participants', 'system:peer-names',
            'peers of an earlier cycle removed, the mode changed: ' || cardinality(who) || ' people');
    END IF;
    RETURN NULL;
END $$;
REVOKE ALL ON FUNCTION cycle_drop_unknown_peers() FROM PUBLIC;
CREATE TRIGGER cycle_drop_unknown_peers AFTER UPDATE OF reviewer_mode ON cycle
    FOR EACH ROW WHEN (NEW.status = 'draft' AND OLD.reviewer_mode = 'admin' AND NEW.reviewer_mode <> 'admin')
    EXECUTE FUNCTION cycle_drop_unknown_peers();
