-- Migration 0340 (start check: the database must not be older than the code). No BEGIN/COMMIT (the applier wraps the
-- file).
--
-- The application roles cannot read `schema_migrations`; this answers only which of the given file names are not in it.
-- An empty table (0001 makes it; the files were run by hand, as the tests do) = nothing to compare with.
CREATE FUNCTION schema_missing(p_files text[]) RETURNS text[]
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp AS $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM schema_migrations) THEN
        RETURN '{}';
    END IF;
    RETURN ARRAY(SELECT f FROM unnest(p_files) f
                  WHERE NOT EXISTS (SELECT 1 FROM schema_migrations m WHERE m.filename = f) ORDER BY f);
END $$;
REVOKE ALL ON FUNCTION schema_missing(text[]) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION schema_missing(text[])
    TO surveys_web, surveys_submit, surveys_aggregate, surveys_sync, surveys_notify, surveys_retention;
