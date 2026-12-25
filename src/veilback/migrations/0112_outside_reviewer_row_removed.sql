-- Migration 0112 (removing an outside reviewer's row withdraws the invitation). No BEGIN/COMMIT.
--
-- A draft's lists are edited on several pages. When the last row of an outside reviewer goes, the invitation is
-- withdrawn and its unsent mail dropped; before, it stayed active, the link was mailed and the same person could not
-- be invited again. In the database, so that no page can forget it. After the launch rows stay (N6).
-- The audit line is the one of the «withdraw» button. Its actor is `portal`: the page that removed the row writes who.
CREATE FUNCTION external_reviewer_follows_rows() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER
    SET search_path = pg_catalog, public, pg_temp AS $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM cycle c WHERE c.id = OLD.cycle_id AND c.status = 'draft') THEN
        RETURN NULL;
    END IF;
    -- Wait for whoever is changing this person's rows (below); the next statement then sees what they left.
    PERFORM 1 FROM external_reviewer e WHERE e.cycle_id = OLD.cycle_id AND e.email = lower(OLD.reviewer)
       AND e.revoked_at IS NULL FOR UPDATE;
    IF FOUND AND NOT EXISTS (SELECT 1 FROM participant p WHERE p.cycle_id = OLD.cycle_id
                              AND lower(p.reviewer) = lower(OLD.reviewer)) THEN
        UPDATE external_reviewer SET revoked_at = now(), pass_hash = NULL, code_hash = NULL
         WHERE cycle_id = OLD.cycle_id AND email = lower(OLD.reviewer);  -- 0069 drops the mail
        INSERT INTO cycle_audit (cycle_id, action, actor, detail)
        VALUES (OLD.cycle_id, 'participants', 'portal', 'external reviewer withdrawn');
    END IF;
    RETURN NULL;
END $$;
REVOKE ALL ON FUNCTION external_reviewer_follows_rows() FROM PUBLIC;
CREATE TRIGGER external_reviewer_follows_rows AFTER DELETE ON participant
    FOR EACH ROW WHEN (OLD.role = 'peer') EXECUTE FUNCTION external_reviewer_follows_rows();

-- The other half: a new row of an outside reviewer waits for a removal in progress, and none is added under a withdrawn
-- invitation (RETURN NULL: nothing inserted, as in 0110). `invite` renews the invitation first. Somebody who has
-- joined the company since is an ordinary colleague.
CREATE FUNCTION participant_needs_invitation() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER
    SET search_path = pg_catalog, public, pg_temp AS $$
DECLARE
    withdrawn boolean;
BEGIN
    SELECT e.revoked_at IS NOT NULL INTO withdrawn FROM external_reviewer e
     WHERE e.cycle_id = NEW.cycle_id AND e.email = lower(NEW.reviewer) FOR SHARE;
    IF withdrawn AND NOT EXISTS (SELECT 1 FROM directory d WHERE lower(d.work_email) = lower(NEW.reviewer)) THEN
        RETURN NULL;
    END IF;
    RETURN NEW;
END $$;
REVOKE ALL ON FUNCTION participant_needs_invitation() FROM PUBLIC;
CREATE TRIGGER participant_needs_invitation BEFORE INSERT ON participant
    FOR EACH ROW WHEN (NEW.role = 'peer') EXECUTE FUNCTION participant_needs_invitation();

-- Drafts whose row was removed before this upgrade. After CREATE TRIGGER, whose lock on `participant` keeps every writer
-- out until this migration is committed.
WITH gone AS (
    UPDATE external_reviewer e SET revoked_at = now(), pass_hash = NULL, code_hash = NULL
     WHERE e.revoked_at IS NULL
       AND EXISTS (SELECT 1 FROM cycle c WHERE c.id = e.cycle_id AND c.status = 'draft')
       AND NOT EXISTS (SELECT 1 FROM participant p WHERE p.cycle_id = e.cycle_id AND lower(p.reviewer) = e.email)
    RETURNING e.cycle_id)
INSERT INTO cycle_audit (cycle_id, action, actor, detail)
SELECT cycle_id, 'participants', 'portal', 'external reviewer withdrawn' FROM gone;
