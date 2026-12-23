-- Migration 0094. No BEGIN/COMMIT (the applier wraps the file).
--
-- A reviewer may decline one form («не можу оцінити цю людину»). The flag only stops the reminders and takes the form
-- off the reviewer's own to-do list. `done` stays false, so progress and every count are those of a form nobody
-- answered; no permission is issued, no threshold changes, nothing is audited. The flag is erased when the cycle
-- leaves 'launched'.
ALTER TABLE participant ADD COLUMN declined boolean NOT NULL DEFAULT false;
ALTER TABLE participant ADD CONSTRAINT participant_self_not_declined CHECK (NOT (declined AND role = 'self'));
GRANT SELECT (declined) ON participant TO surveys_notify;

-- Decline (p_declined) or take back. False = not allowed and nothing changed: the cycle is not running, the deadline has
-- passed (declining only: taking back stays possible while the cycle runs, as sending does), the row is not an approved non-self row of this reviewer, or (for a decline) a permission to answer was
-- already issued for it, now or before an HR re-issue: an answer may be in, and declining would not remove it.
-- Locks: the cycle (a close waits, then erases the flag), then the row (an issuance waits, then sees the flag; see
-- claim_issuance). The issuance check is a later statement, so it sees a permission committed while the row lock was
-- awaited.
CREATE FUNCTION set_ballot_declined(p_cycle uuid, p_reviewer text, p_reviewee text, p_role text, p_declined boolean)
    RETURNS boolean LANGUAGE plpgsql SET search_path = pg_catalog, public, pg_temp AS $$
DECLARE
    r record;
BEGIN
    PERFORM 1 FROM cycle c WHERE c.id = p_cycle AND c.status = 'launched'
        AND (NOT p_declined OR c.closes_at IS NULL OR c.closes_at > clock_timestamp()) FOR SHARE;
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
REVOKE ALL ON FUNCTION set_ballot_declined(uuid, text, text, text, boolean) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION set_ballot_declined(uuid, text, text, text, boolean) TO surveys_web;

-- SECURITY DEFINER: whichever role closes or abandons the cycle, no refusal outlives it.
CREATE FUNCTION participant_forget_declined() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER
    SET search_path = pg_catalog, public, pg_temp AS $$
BEGIN
    UPDATE participant SET declined = false WHERE cycle_id = NEW.id AND declined;
    RETURN NULL;
END $$;
REVOKE ALL ON FUNCTION participant_forget_declined() FROM PUBLIC;
CREATE TRIGGER participant_forget_declined AFTER UPDATE OF status ON cycle FOR EACH ROW
    WHEN (OLD.status = 'launched' AND NEW.status IS DISTINCT FROM 'launched')
    EXECUTE FUNCTION participant_forget_declined();
