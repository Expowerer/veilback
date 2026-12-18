-- surveys database, migration 0044 (surveys-split: the crypto label namespace is a per-deployment setting).
-- The receipt label is "<namespace>/v1/receipt/" + token (RULES T2). The namespace lives in the one-row table
-- protocol_config, which record_cycle_receipts reads. It is seeded here from the session setting
-- `surveys.protocol_namespace` (the migration appliers set it, in the same transaction, from the host's configured
-- namespace; absent = the core default 'veilback'), so a deployment that already holds cycles keeps its labels.
-- A trigger freezes the value once any cycle exists. Every process that touches ciphertext also compares this row
-- with its configured namespace at start and refuses to run on a mismatch (veilback/core/protocol.py check_db).
-- 0020's literal label is the core default and is superseded here before any receipt can exist on a fresh database;
-- a database that applied 0020 earlier keeps its stored receipts. Redefines the function only, so the owner, search_path and grants of 0020 stay; the
-- REVOKE/GRANT are repeated to make that explicit. No BEGIN/COMMIT (the applier wraps the file in one transaction).
CREATE TABLE protocol_config (
    singleton boolean PRIMARY KEY DEFAULT true CHECK (singleton),
    namespace text NOT NULL CHECK (namespace ~ '^[a-z0-9-]{3,40}$')
);
INSERT INTO protocol_config (namespace)
    VALUES (COALESCE(NULLIF(current_setting('surveys.protocol_namespace', true), ''), 'veilback'));
REVOKE ALL ON protocol_config FROM PUBLIC;
GRANT SELECT ON protocol_config TO surveys_web, surveys_aggregate;

CREATE FUNCTION protocol_config_guard() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP IN ('DELETE', 'TRUNCATE') THEN
        RAISE EXCEPTION 'protocol_config is a fixed one-row table';
    END IF;
    IF NEW.namespace IS DISTINCT FROM OLD.namespace AND EXISTS (SELECT 1 FROM cycle) THEN
        RAISE EXCEPTION 'the protocol namespace cannot change once a cycle exists (labels are bound into its ciphertext)';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER protocol_config_guard BEFORE UPDATE OR DELETE ON protocol_config
    FOR EACH ROW EXECUTE FUNCTION protocol_config_guard();
CREATE TRIGGER protocol_config_no_truncate BEFORE TRUNCATE ON protocol_config
    FOR EACH STATEMENT EXECUTE FUNCTION protocol_config_guard();

CREATE OR REPLACE FUNCTION record_cycle_receipts(p_cycle uuid) RETURNS integer
    LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp AS $$
DECLARE
    n integer;
BEGIN
    IF NOT EXISTS (SELECT 1 FROM cycle WHERE id = p_cycle AND status = 'closed') THEN
        RAISE EXCEPTION 'receipts are recorded only for a closed cycle (rule T3)';
    END IF;
    INSERT INTO receipt (cycle_id, receipt_hash)
        SELECT cycle_id, sha256(convert_to((SELECT namespace FROM protocol_config) || '/v1/receipt/', 'UTF8') || token)
          FROM spent_token WHERE cycle_id = p_cycle
        ON CONFLICT DO NOTHING;
    GET DIAGNOSTICS n = ROW_COUNT;
    RETURN n;
END $$;
REVOKE ALL ON FUNCTION record_cycle_receipts(uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION record_cycle_receipts(uuid) TO surveys_aggregate;
