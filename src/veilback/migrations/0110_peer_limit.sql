-- Migration 0110 (the limit of six colleagues holds when several people add at once). No BEGIN/COMMIT (the applier
-- wraps the file).
--
-- `add_peer` counts and inserts in one statement, but two transactions at the same moment each see five and both
-- insert. The trigger queues the writers of one person's list and counts again, with a fresh snapshot, after the
-- wait. A seventh row is not taken (RETURN NULL: the caller sees that nothing was inserted, as for any other refusal
-- of `add_peer`). Lists that are already longer stay as they are. The number is the web app's MAX_PEERS.
CREATE FUNCTION participant_peer_limit() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER
    SET search_path = pg_catalog, public, pg_temp AS $$
BEGIN
    IF NEW.role = 'peer' THEN
        PERFORM pg_advisory_xact_lock(hashtextextended('peers ' || NEW.cycle_id || ' ' || lower(NEW.reviewee), 0));
        IF (SELECT count(*) FROM participant p WHERE p.cycle_id = NEW.cycle_id AND p.role = 'peer'
                AND lower(p.reviewee) = lower(NEW.reviewee) AND lower(p.reviewer) <> lower(NEW.reviewer)) >= 6 THEN
            RETURN NULL;
        END IF;
    END IF;
    RETURN NEW;
END $$;
REVOKE ALL ON FUNCTION participant_peer_limit() FROM PUBLIC;
CREATE TRIGGER participant_peer_limit BEFORE INSERT ON participant
    FOR EACH ROW EXECUTE FUNCTION participant_peer_limit();
