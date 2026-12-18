-- surveys database, migration 0005 (RULES G6, J6): at most as many stored answers per cycle x reviewee x role
-- as there are assigned participants (self = 1). No BEGIN/COMMIT (the applier wraps the file in one transaction).
--
-- "Assigned" = every `participant` row of the cycle x reviewee x role, `approved` or not. This matches the
-- existing assigned_manager_count view (A3/J4); `approved` is not used by any count yet.
--
-- Nobody gets a reviewer identity: the job reads a count-only view, the relay reads a count-only function.

-- J6: assigned participants per cycle x reviewee x role, no reviewer emails.
CREATE VIEW assigned_role_count AS
    SELECT cycle_id, reviewee, role, count(*)::integer AS assigned
    FROM participant
    GROUP BY cycle_id, reviewee, role;
GRANT SELECT ON assigned_role_count TO surveys_aggregate;

-- G6: how many more answers the relay may still accept (assigned minus stored; never below 0). The relay
-- subtracts the answers still waiting in its own memory. A definer function, because surveys_submit has no
-- SELECT on participant or submission. It leaks two counts, no person.
CREATE FUNCTION relay_slots_left(p_cycle uuid, p_reviewee text, p_role text) RETURNS integer
    LANGUAGE sql STABLE SECURITY DEFINER SET search_path = public, pg_catalog AS $$
    SELECT greatest(
        (SELECT count(*) FROM participant WHERE cycle_id = p_cycle AND reviewee = p_reviewee AND role = p_role)
        - (SELECT count(*) FROM submission WHERE cycle_id = p_cycle AND reviewee = p_reviewee AND role = p_role),
        0)::integer
$$;
REVOKE ALL ON FUNCTION relay_slots_left(uuid, text, text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION relay_slots_left(uuid, text, text) TO surveys_submit;

-- G6 backstop: refuses an insert past the cap, whoever inserts. SQLSTATE 'SV001' lets the relay tell this
-- refusal from any other error. The advisory lock serialises inserts for one cycle x reviewee x role, so two
-- concurrent inserts cannot both pass the count (READ COMMITTED: the second sees the first once it commits).
-- A draft cycle accepts no ballots (the relay needs a launched cycle), so it is not capped.
CREATE FUNCTION submission_enforce_cap() RETURNS trigger
    LANGUAGE plpgsql SECURITY DEFINER SET search_path = public, pg_catalog AS $$
BEGIN
    IF EXISTS (SELECT 1 FROM cycle WHERE id = NEW.cycle_id AND status = 'draft') THEN
        RETURN NEW;
    END IF;
    PERFORM pg_advisory_xact_lock(hashtextextended(NEW.cycle_id::text || '|' || NEW.reviewee || '|' || NEW.role, 0));
    IF (SELECT count(*) FROM submission
        WHERE cycle_id = NEW.cycle_id AND reviewee = NEW.reviewee AND role = NEW.role)
       >= (SELECT count(*) FROM participant
           WHERE cycle_id = NEW.cycle_id AND reviewee = NEW.reviewee AND role = NEW.role) THEN
        RAISE EXCEPTION 'answer cap reached (rule G6)' USING ERRCODE = 'SV001';
    END IF;
    RETURN NEW;
END $$;
REVOKE ALL ON FUNCTION submission_enforce_cap() FROM PUBLIC;
CREATE TRIGGER submission_enforce_cap BEFORE INSERT ON submission
    FOR EACH ROW EXECUTE FUNCTION submission_enforce_cap();
