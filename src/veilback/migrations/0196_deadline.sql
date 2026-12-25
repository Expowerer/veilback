-- Migration 0196 (nothing after the deadline). No BEGIN/COMMIT (the applier wraps the file).
--
-- In a cycle with `owner_rules` the common deadline ends answering: no new permit, no new or changed answer, no decline
-- and no taking one back. An extension (0197) reopens all of it. A cycle launched before keeps accepting until it closes.

-- The relay checks a signature only for a cycle that still accepts. `cycle_launched` stays as it is: it decides when the
-- relay writes a cycle's last batch, which is at the close and never at the deadline.
CREATE VIEW cycle_accepting AS
    SELECT id FROM cycle WHERE status = 'launched' AND (NOT owner_rules OR closes_at IS NULL OR closes_at > now());
GRANT SELECT ON cycle_accepting TO surveys_submit;

CREATE FUNCTION issuance_before_deadline() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER
    SET search_path = pg_catalog, public, pg_temp AS $$
BEGIN
    IF EXISTS (SELECT 1 FROM cycle c WHERE c.id = NEW.cycle_id AND c.owner_rules AND c.closes_at <= clock_timestamp()) THEN
        RAISE EXCEPTION 'the deadline has passed';
    END IF;
    RETURN NEW;
END $$;
REVOKE ALL ON FUNCTION issuance_before_deadline() FROM PUBLIC;
CREATE TRIGGER issuance_before_deadline BEFORE INSERT ON issuance
    FOR EACH ROW EXECUTE FUNCTION issuance_before_deadline();

-- The 0094 definition plus, for the new rules: taking a decline back also ends at the deadline, and a manager never
-- declines (colleagues and direct reports may).
CREATE OR REPLACE FUNCTION set_ballot_declined(p_cycle uuid, p_reviewer text, p_reviewee text, p_role text, p_declined boolean)
    RETURNS boolean LANGUAGE plpgsql SET search_path = pg_catalog, public, pg_temp AS $$
DECLARE
    r record;
BEGIN
    PERFORM 1 FROM cycle c WHERE c.id = p_cycle AND c.status = 'launched'
        AND ((NOT p_declined AND NOT c.owner_rules) OR c.closes_at IS NULL OR c.closes_at > clock_timestamp())
        AND NOT (p_declined AND c.owner_rules AND p_role IN ('manager', 'manager2')) FOR SHARE;
    IF NOT FOUND THEN
        RETURN false;
    END IF;
    SELECT p.reviewer, p.reviewee, p.role INTO r FROM participant p
        WHERE p.cycle_id = p_cycle AND lower(p.reviewer) = lower(p_reviewer) AND lower(p.reviewee) = lower(p_reviewee)
          AND p.role = p_role AND p.approved AND p.role <> 'self' AND NOT p.done FOR UPDATE;
    IF NOT FOUND THEN
        RETURN false;
    END IF;
    IF p_declined AND (
        EXISTS (SELECT 1 FROM issuance i WHERE i.cycle_id = p_cycle AND lower(i.reviewer) = lower(r.reviewer)
                 AND lower(i.reviewee) = lower(r.reviewee) AND i.role = r.role)
        OR EXISTS (SELECT 1 FROM ballot_reissue b WHERE b.cycle_id = p_cycle AND lower(b.reviewer) = lower(r.reviewer)
                    AND lower(b.reviewee) = lower(r.reviewee) AND b.role = r.role)) THEN
        RETURN false;
    END IF;
    UPDATE participant p SET declined = p_declined
        WHERE p.cycle_id = p_cycle AND p.reviewer = r.reviewer AND p.reviewee = r.reviewee AND p.role = r.role;
    RETURN true;
END $$;
