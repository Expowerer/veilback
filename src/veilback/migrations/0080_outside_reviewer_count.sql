-- Migration 0080. No BEGIN/COMMIT (the applier wraps the file).
--
-- F4: whoever controls outside mailboxes can answer as those guests and subtract their own answers from the peer
-- group, so a reviewee's peer threshold rises by one for every outside reviewer who could have answered. The number is
-- frozen at launch, when participants lock: the retention purge may later delete the invitation and its participant
-- row of a cycle that is not aggregated yet, and the count must not drop to 0 then. Counts only: no guest identity,
-- and nothing about which answer came from whom.

CREATE TABLE outside_reviewer_count (
    cycle_id uuid NOT NULL REFERENCES cycle (id),
    reviewee text NOT NULL,
    n        integer NOT NULL CHECK (n > 0),
    PRIMARY KEY (cycle_id, reviewee)
);

-- An invitation withdrawn before launch has no participant row any more (`repo_guest.revoke`), so every peer row with
-- an invitation behind it counts, whatever happens to the invitation afterwards.
CREATE FUNCTION outside_reviewer_freeze() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER
    SET search_path = pg_catalog, public, pg_temp AS $$
BEGIN
    DELETE FROM outside_reviewer_count WHERE cycle_id = NEW.id;
    INSERT INTO outside_reviewer_count (cycle_id, reviewee, n)
    SELECT p.cycle_id, lower(p.reviewee), count(*)::integer FROM participant p
     WHERE p.cycle_id = NEW.id AND p.role = 'peer'
       AND EXISTS (SELECT 1 FROM external_reviewer e WHERE e.cycle_id = p.cycle_id AND e.email = lower(p.reviewer))
     GROUP BY p.cycle_id, lower(p.reviewee);
    RETURN NEW;
END $$;
REVOKE ALL ON FUNCTION outside_reviewer_freeze() FROM PUBLIC;
CREATE TRIGGER outside_reviewer_freeze AFTER UPDATE OF status ON cycle
    FOR EACH ROW WHEN (OLD.status = 'draft' AND NEW.status <> 'draft') EXECUTE FUNCTION outside_reviewer_freeze();

-- Cycles launched before this migration.
INSERT INTO outside_reviewer_count (cycle_id, reviewee, n)
SELECT p.cycle_id, lower(p.reviewee), count(*)::integer FROM participant p JOIN cycle c ON c.id = p.cycle_id
 WHERE c.status <> 'draft' AND p.role = 'peer'
   AND EXISTS (SELECT 1 FROM external_reviewer e WHERE e.cycle_id = p.cycle_id AND e.email = lower(p.reviewer))
 GROUP BY p.cycle_id, lower(p.reviewee);

-- The aggregation job's only way to the number.
CREATE FUNCTION outside_reviewer_counts(p_cycle uuid) RETURNS TABLE (reviewee text, n integer)
    LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp AS $$
    SELECT o.reviewee, o.n FROM outside_reviewer_count o WHERE o.cycle_id = p_cycle
$$;
REVOKE ALL ON FUNCTION outside_reviewer_counts(uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION outside_reviewer_counts(uuid) TO surveys_aggregate;

-- Retention, class `participation`: the rows name a reviewee.
GRANT SELECT (cycle_id), DELETE ON outside_reviewer_count TO surveys_retention;
