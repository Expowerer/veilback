-- Migration 0085. No BEGIN/COMMIT (the applier wraps the file).
--
-- The list of reviewers is fixed at launch. The report decides at aggregation which groups are large enough to show,
-- from the rows as they are then: a reviewer added to a launched cycle could open a group that was to stay hidden while
-- only one or two of its people are really unknown. So, outside a draft, no role may add a `participant` row, move one,
-- give it another person or role, or change its approval. `done` (and `nominated_by`) stay writable.

-- SECURITY DEFINER: FOR SHARE needs UPDATE on `cycle`, and the answer must not depend on the caller's grants. The row
-- lock makes a write and a launch wait for each other: whichever comes second sees the first one.
CREATE FUNCTION participant_list_frozen() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER
    SET search_path = pg_catalog, public, pg_temp AS $$
DECLARE
    from_cycle uuid := NEW.cycle_id;
    st text;
BEGIN
    IF TG_OP = 'UPDATE' THEN
        IF (NEW.cycle_id, NEW.reviewee, NEW.reviewer, NEW.role, NEW.approved)
           IS NOT DISTINCT FROM (OLD.cycle_id, OLD.reviewee, OLD.reviewer, OLD.role, OLD.approved) THEN
            RETURN NEW;
        END IF;
        from_cycle := OLD.cycle_id;
    END IF;
    FOR st IN SELECT c.status FROM cycle c WHERE c.id IN (from_cycle, NEW.cycle_id) ORDER BY c.id FOR SHARE LOOP
        IF st <> 'draft' THEN
            RAISE EXCEPTION 'the list of reviewers is fixed at launch';
        END IF;
    END LOOP;
    RETURN NEW;
END $$;
REVOKE ALL ON FUNCTION participant_list_frozen() FROM PUBLIC;
CREATE TRIGGER participant_list_frozen BEFORE INSERT OR UPDATE OF cycle_id, reviewee, reviewer, role, approved
    ON participant FOR EACH ROW EXECUTE FUNCTION participant_list_frozen();

-- The 0015 definition, narrower: in a launched cycle only a proposal nobody approved can go (it takes part in nothing).
CREATE OR REPLACE FUNCTION participant_web_delete_guard() RETURNS trigger LANGUAGE plpgsql
    SET search_path = pg_catalog, public, pg_temp AS $$
DECLARE
    st text := (SELECT status FROM cycle WHERE id = OLD.cycle_id);
BEGIN
    IF current_user = 'surveys_web' THEN
        IF NOT (st = 'draft' OR (OLD.role = 'peer' AND st = 'launched' AND NOT OLD.approved)) THEN
            RAISE EXCEPTION 'the web role removes an unapproved proposal of a launched cycle, or any row of a draft (rules N6, C8)';
        END IF;
        IF EXISTS (SELECT 1 FROM issuance i WHERE i.cycle_id = OLD.cycle_id AND i.reviewer = OLD.reviewer
                    AND i.reviewee = OLD.reviewee AND i.role = OLD.role) THEN
            RAISE EXCEPTION 'a ballot was already issued for this assignment (rule N6)';
        END IF;
    END IF;
    RETURN OLD;
END $$;

-- The 0069 definition plus one rule: an outside reviewer's seat cannot be handed to somebody else after the draft by
-- giving the invitation a new link, a new one-time test link or a new name. Withdrawing it stays possible.
CREATE OR REPLACE FUNCTION external_reviewer_guard() RETURNS trigger LANGUAGE plpgsql
    SET search_path = pg_catalog, public, pg_temp AS $$
BEGIN
    IF TG_OP = 'UPDATE' THEN
        IF NEW.cycle_id <> OLD.cycle_id OR NEW.email <> OLD.email THEN
            RAISE EXCEPTION 'an invitation cannot be moved to another cycle or address';
        END IF;
        IF (NEW.token_hash IS DISTINCT FROM OLD.token_hash OR NEW.display_name IS DISTINCT FROM OLD.display_name
            OR (NEW.pass_hash IS NOT NULL AND NEW.pass_hash IS DISTINCT FROM OLD.pass_hash))
           AND NOT EXISTS (SELECT 1 FROM cycle c WHERE c.id = NEW.cycle_id AND c.status = 'draft') THEN
            RAISE EXCEPTION 'the list of reviewers is fixed at launch';
        END IF;
        IF NOT (OLD.revoked_at IS NOT NULL AND NEW.revoked_at IS NULL) THEN
            RETURN NEW;
        END IF;
    END IF;
    IF NOT EXISTS (SELECT 1 FROM cycle c WHERE c.id = NEW.cycle_id AND c.status = 'draft' AND c.kind = '360') THEN
        RAISE EXCEPTION 'an outside reviewer is invited into a draft 360 cycle only';
    END IF;
    IF EXISTS (SELECT 1 FROM directory d WHERE lower(d.work_email) = NEW.email) THEN
        RAISE EXCEPTION 'a directory person is not an outside reviewer';
    END IF;
    RETURN NEW;
END $$;
