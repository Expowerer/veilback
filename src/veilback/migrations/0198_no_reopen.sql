-- Migration 0198 (when a form may be opened again). No BEGIN/COMMIT (the applier wraps the file).
--
-- In a cycle with `owner_rules` a form that arrived is never opened again (reissue_ballot() of 0034 refuses a done row)
-- and after the deadline HR gives no second permit at all. reissue_ballot() deletes the issuance row and then writes
-- this marker: refusing the marker rolls the whole function back.
CREATE FUNCTION ballot_reissue_closed() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER
    SET search_path = pg_catalog, public, pg_temp AS $$
BEGIN
    IF EXISTS (SELECT 1 FROM cycle c WHERE c.id = NEW.cycle_id AND c.owner_rules AND c.closes_at <= clock_timestamp()) THEN
        RAISE EXCEPTION 'the deadline has passed: a form is not opened again' USING ERRCODE = 'SV105';
    END IF;
    RETURN NEW;
END $$;
REVOKE ALL ON FUNCTION ballot_reissue_closed() FROM PUBLIC;
CREATE TRIGGER ballot_reissue_closed BEFORE INSERT ON ballot_reissue
    FOR EACH ROW EXECUTE FUNCTION ballot_reissue_closed();
