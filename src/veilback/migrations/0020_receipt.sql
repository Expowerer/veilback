-- surveys database, migration 0020 (RULES T1-T9: receipt check). Not security-audited.
-- No BEGIN/COMMIT (the applier wraps the file in one transaction).

-- One row per counted ballot of an aggregated cycle: SHA-256(b"veilback/v1/receipt/" || spent token).
-- It holds no reviewer, reviewee, role or answer, and the spent tokens it comes from are deleted in the same
-- transaction, so the list says only "this many ballots were counted, these are their receipts".
CREATE TABLE receipt (
    cycle_id     uuid  NOT NULL REFERENCES cycle (id),
    receipt_hash bytea NOT NULL CHECK (length(receipt_hash) = 32),
    PRIMARY KEY (cycle_id, receipt_hash)
);
GRANT SELECT ON receipt TO surveys_web;  -- the page serves the whole list of a cycle (T5); nobody can change it

-- The aggregate job has no SELECT on spent_token (0001/0004), so deriving the receipts is a narrow definer
-- function, like destroy_cycle_spent_tokens. It runs before that function, in the same J5 transaction.
CREATE FUNCTION record_cycle_receipts(p_cycle uuid) RETURNS integer
    LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp AS $$
DECLARE
    n integer;
BEGIN
    IF NOT EXISTS (SELECT 1 FROM cycle WHERE id = p_cycle AND status = 'closed') THEN
        RAISE EXCEPTION 'receipts are recorded only for a closed cycle (rule T3)';
    END IF;
    INSERT INTO receipt (cycle_id, receipt_hash)
        SELECT cycle_id, sha256(convert_to('veilback/v1/receipt/', 'UTF8') || token)
          FROM spent_token WHERE cycle_id = p_cycle
        ON CONFLICT DO NOTHING;
    GET DIAGNOSTICS n = ROW_COUNT;
    RETURN n;
END $$;
REVOKE ALL ON FUNCTION record_cycle_receipts(uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION record_cycle_receipts(uuid) TO surveys_aggregate;
