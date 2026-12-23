-- Migration 0088: a sent 360 answer can be sent again in a later version (veilback/core/edit_ballot.py).
-- No BEGIN/COMMIT (the applier wraps the file).
--
-- A later version is one more `submission` row: nothing is updated or deleted, so no row is shown to be the earlier
-- one. `ballot_slot` holds two kinds of opaque hashes of the secret ballot message, written by the relay in the batch:
--   * the marker "this spent ballot is a changeable one" (else a ballot first sent in the unchangeable shape could be
--     sent again in the changeable one and count twice);
--   * one slot per (ballot, version), so a replayed version is not stored again.
-- Neither can be computed from a spent token. No timestamp, no identity, no order column.
CREATE TABLE ballot_slot (
    cycle_id uuid NOT NULL REFERENCES cycle (id) ON DELETE CASCADE,
    slot     bytea PRIMARY KEY CHECK (octet_length(slot) = 48)
);
GRANT INSERT ON ballot_slot TO surveys_submit;
CREATE TRIGGER ballot_slot_refuse_flushed BEFORE INSERT ON ballot_slot
    FOR EACH ROW EXECUTE FUNCTION refuse_flushed_cycle();

-- J5/J7: how many permits were spent, count only (the aggregate role cannot read spent_token). Rows of a cycle beyond
-- one per spent permit are further versions of a changed answer: unreadable ones are not counted (core/report_build.py).
CREATE FUNCTION spent_count(p_cycle uuid) RETURNS integer LANGUAGE sql STABLE SECURITY DEFINER
    SET search_path = pg_catalog, public, pg_temp AS $$
    SELECT count(*)::integer FROM spent_token WHERE cycle_id = p_cycle
$$;
REVOKE ALL ON FUNCTION spent_count(uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION spent_count(uuid) TO surveys_aggregate;

-- J5: the slots go with the spent tokens (same definer function, same callers; the count stays that of the tokens).
CREATE OR REPLACE FUNCTION destroy_cycle_spent_tokens(p_cycle uuid) RETURNS integer
    LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp AS $$
DECLARE
    n integer;
BEGIN
    IF NOT EXISTS (SELECT 1 FROM cycle WHERE id = p_cycle AND status = 'closed') THEN
        RAISE EXCEPTION 'spent tokens are destroyed only for a closed cycle (rule J1)';
    END IF;
    DELETE FROM ballot_slot WHERE cycle_id = p_cycle;
    DELETE FROM spent_token WHERE cycle_id = p_cycle;
    GET DIAGNOSTICS n = ROW_COUNT;
    RETURN n;
END $$;
