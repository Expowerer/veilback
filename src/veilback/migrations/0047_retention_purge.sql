-- Migration 0047: retention purge job (veilback.jobs.retention_purge). No BEGIN/COMMIT (the applier wraps the file).
--
-- 1. A dedicated least-privilege role `surveys_retention`. It can delete only the rows of the retention classes and read
--    only the columns those deletes filter on. It has no privilege on submission, spent_token, wrapped_share, cycle_key
--    or any key material; it learns about leftover raw data through a counts-only definer function (section 4).
-- 2. `cycle_aggregation_time`: when a cycle was aggregated. Receipts, participation and re-issue records carry no time
--    of their own (on purpose: no per-person or per-ballot timestamp), so their retention clock is the cycle's.
-- 3. `retention_purge_record`: what each run removed. Class, cycle id, row count, run time, mode. No person data.
-- 4. `retention_raw_leftovers()`: for aggregated cycles, how many raw answers, spent tokens or key shares still exist.
--    Aggregation deletes them; the purge job only asserts that none remain.
-- 5. `directory_gone`: when a signed-in person was first missed in the directory (the directory copy keeps no history, so
--    the purge job keeps this clock itself).
-- 6. A purge may delete released report versions; every other role still cannot (the 0028 trigger stays for them).

DO $$ BEGIN
    IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'surveys_retention') THEN
        CREATE ROLE surveys_retention NOLOGIN;
    END IF;
END $$;
GRANT USAGE ON SCHEMA public TO surveys_retention;
DO $$ BEGIN
    EXECUTE format('GRANT CONNECT ON DATABASE %I TO surveys_retention', current_database());
END $$;

-- 2.
CREATE TABLE cycle_aggregation_time (
    cycle_id      uuid PRIMARY KEY REFERENCES cycle (id),
    aggregated_at timestamptz NOT NULL DEFAULT now()
);
-- Cycles aggregated before this migration: the best known time is now (keeps their data at most one period longer).
INSERT INTO cycle_aggregation_time (cycle_id) SELECT cycle_id FROM published_counts WHERE destroyed > 0
    ON CONFLICT DO NOTHING;

CREATE FUNCTION cycle_aggregation_time_stamp() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER
    SET search_path = pg_catalog, public, pg_temp AS $$
BEGIN
    INSERT INTO cycle_aggregation_time (cycle_id) VALUES (NEW.cycle_id) ON CONFLICT DO NOTHING;
    RETURN NEW;
END $$;
REVOKE ALL ON FUNCTION cycle_aggregation_time_stamp() FROM PUBLIC;
CREATE TRIGGER cycle_aggregation_time_stamp AFTER INSERT OR UPDATE ON published_counts
    FOR EACH ROW WHEN (NEW.destroyed > 0) EXECUTE FUNCTION cycle_aggregation_time_stamp();

-- 3.
CREATE TABLE retention_purge_record (
    id           bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    class        text NOT NULL,
    cycle_id     uuid,                      -- NULL for classes that belong to no cycle, or when nothing was removed
    rows_removed integer NOT NULL CHECK (rows_removed >= 0),
    mode         text NOT NULL CHECK (mode IN ('scheduled', 'after_restore')),
    run_at       timestamptz NOT NULL DEFAULT now()
);
GRANT SELECT, INSERT ON retention_purge_record TO surveys_retention;
GRANT SELECT ON retention_purge_record TO surveys_web;

-- 5.
CREATE TABLE directory_gone (
    work_email       text PRIMARY KEY,
    first_missing_at timestamptz NOT NULL
);

-- 1. Grants: delete rights, and SELECT only on the columns a WHERE clause needs.
GRANT SELECT (cycle_id, reviewee, released_at), DELETE ON report TO surveys_retention;
GRANT SELECT (cycle_id, reviewee), DELETE ON report_version TO surveys_retention;
GRANT SELECT (cycle_id, reviewee), DELETE ON report_access_override TO surveys_retention;
GRANT SELECT (cycle_id), DELETE ON receipt TO surveys_retention;
GRANT SELECT (cycle_id, at), DELETE ON cycle_audit TO surveys_retention;
GRANT SELECT (cycle_id, created_at), DELETE ON reminder_record TO surveys_retention;
GRANT SELECT (cycle_id, reviewee, reviewer, role), DELETE ON participant TO surveys_retention;
GRANT SELECT (id, status) ON cycle TO surveys_retention;  -- the 0012 delete trigger reads the status, whoever deletes
GRANT SELECT (cycle_id, reviewee, reviewer, role), DELETE ON ballot_reissue TO surveys_retention;
GRANT SELECT (cycle_id), DELETE ON issuance TO surveys_retention;
GRANT SELECT (work_email) ON directory TO surveys_retention;
GRANT SELECT, DELETE ON directory_signin TO surveys_retention;
GRANT SELECT, INSERT, DELETE ON directory_gone TO surveys_retention;
GRANT SELECT ON cycle_aggregation_time TO surveys_retention;

-- 6. The 0028 trigger: updates and truncation stay refused for everyone; a DELETE is allowed to the retention role only.
CREATE OR REPLACE FUNCTION report_version_readonly() RETURNS trigger LANGUAGE plpgsql
    SET search_path = pg_catalog, public, pg_temp AS $$
BEGIN
    IF TG_OP = 'DELETE' AND current_user = 'surveys_retention' THEN
        RETURN OLD;
    END IF;
    RAISE EXCEPTION 'a released report version is kept read-only (rule V3)';
END $$;

-- 4. Counts only, no row content and no person. The job cannot read these tables itself.
CREATE FUNCTION retention_raw_leftovers() RETURNS TABLE (cycle_id uuid, class text, n integer)
    LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp AS $$
    SELECT a.cycle_id, 'submission', count(*)::integer FROM cycle_aggregation_time a
      JOIN submission s ON s.cycle_id = a.cycle_id GROUP BY a.cycle_id
    UNION ALL
    SELECT a.cycle_id, 'spent_token', count(*)::integer FROM cycle_aggregation_time a
      JOIN spent_token t ON t.cycle_id = a.cycle_id GROUP BY a.cycle_id
    UNION ALL
    SELECT a.cycle_id, 'wrapped_share', count(*)::integer FROM cycle_aggregation_time a
      JOIN wrapped_share w ON w.cycle_id = a.cycle_id GROUP BY a.cycle_id
$$;
REVOKE ALL ON FUNCTION retention_raw_leftovers() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION retention_raw_leftovers() TO surveys_retention;
