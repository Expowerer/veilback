-- Migration 0042. No BEGIN/COMMIT (the applier wraps it).
-- J5 writes received/rejected/destroyed once. After that (destroyed > 0) a second aggregate run, which finds no
-- submissions, would overwrite them with 0 and block the cycle release for good (V4 needs destroyed > 0).
-- The database refuses any change of the three counts once destroyed > 0; other columns stay writable.
CREATE FUNCTION published_counts_freeze() RETURNS trigger LANGUAGE plpgsql
    SET search_path = pg_catalog, public, pg_temp AS $$
BEGIN
    IF OLD.destroyed > 0 AND (NEW.received IS DISTINCT FROM OLD.received
                              OR NEW.rejected IS DISTINCT FROM OLD.rejected
                              OR NEW.destroyed IS DISTINCT FROM OLD.destroyed) THEN
        RAISE EXCEPTION 'the published counts of an aggregated cycle are frozen (rule J5)';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER published_counts_freeze BEFORE UPDATE OF received, rejected, destroyed ON published_counts
    FOR EACH ROW EXECUTE FUNCTION published_counts_freeze();
