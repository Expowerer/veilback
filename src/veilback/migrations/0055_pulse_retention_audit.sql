-- Migration 0055 (pulse / eNPS waves, slice 1: retention, audit actions). No BEGIN/COMMIT (the applier wraps the file).
--
-- 1. Retention. The class `pulse_results` (default 1825 days, like `reports`) lives in the purge job's DEFAULT_DAYS/STEPS
--    tables, not in the database; the job lane adds it. Its anchor is cycle_aggregation_time (0047), which the stamp
--    trigger writes when published_counts.destroyed turns > 0. Here: the purge role's grants on the new tables.
--    The delete of a pulse_result row by surveys_retention is allowed by the read-only trigger of 0054, nobody else.
-- 2. retention_raw_leftovers() also reports roster rows (pulse_audience / pulse_issuance) that survive aggregation, so
--    the "raw leftovers" check fails loudly if P16 was not honoured. The 0047 body is kept; two branches are added.
-- 3. Audit actions for pulse waves (names only, no person).
-- 4. Real-mode gate: NOT in the database. The run mode is read from the process environment (core/run_mode.py), and a
--    cycle's name or a column never makes a process real or test; so the gate "no pulse launch in real mode unless an
--    explicit setting says so" belongs in Python (the web launch step), next to the other run-mode gates.

-- 1.
GRANT SELECT (cycle_id), DELETE ON pulse_result TO surveys_retention;
GRANT SELECT (cycle_id), DELETE ON pulse_issuance TO surveys_retention;
GRANT SELECT (cycle_id), DELETE ON pulse_audience TO surveys_retention;

-- 2.
CREATE OR REPLACE FUNCTION retention_raw_leftovers() RETURNS TABLE (cycle_id uuid, class text, n integer)
    LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp AS $$
    SELECT a.cycle_id, 'submission', count(*)::integer FROM cycle_aggregation_time a
      JOIN submission s ON s.cycle_id = a.cycle_id GROUP BY a.cycle_id
    UNION ALL
    SELECT a.cycle_id, 'spent_token', count(*)::integer FROM cycle_aggregation_time a
      JOIN spent_token t ON t.cycle_id = a.cycle_id GROUP BY a.cycle_id
    UNION ALL
    SELECT a.cycle_id, 'wrapped_share', count(*)::integer FROM cycle_aggregation_time a
      JOIN wrapped_share w ON w.cycle_id = a.cycle_id GROUP BY a.cycle_id
    UNION ALL
    SELECT a.cycle_id, 'pulse_audience', count(*)::integer FROM cycle_aggregation_time a
      JOIN pulse_audience p ON p.cycle_id = a.cycle_id GROUP BY a.cycle_id
    UNION ALL
    SELECT a.cycle_id, 'pulse_issuance', count(*)::integer FROM cycle_aggregation_time a
      JOIN pulse_issuance p ON p.cycle_id = a.cycle_id GROUP BY a.cycle_id
$$;

-- 3. Read from the live constraint and extended, like 0041, so the order of the lanes' migrations does not matter.
DO $$
DECLARE
    def text;
    newdef text;
BEGIN
    SELECT pg_get_constraintdef(oid) INTO def FROM pg_constraint
     WHERE conname = 'cycle_audit_action_check' AND conrelid = 'cycle_audit'::regclass;
    newdef := regexp_replace(def, '\]\)\)\)\s*$',
        ', ''pulse_launch''::text, ''pulse_remind''::text, ''pulse_export''::text])))');
    IF def IS NULL OR newdef = def THEN
        RAISE EXCEPTION 'cycle_audit_action_check has an unexpected shape: %', def;
    END IF;
    ALTER TABLE cycle_audit DROP CONSTRAINT cycle_audit_action_check;
    EXECUTE 'ALTER TABLE cycle_audit ADD CONSTRAINT cycle_audit_action_check ' || newdef;
END $$;
