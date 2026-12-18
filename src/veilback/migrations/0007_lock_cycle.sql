-- Migration 0007 (RULES C3, R4, F2, J1). No BEGIN/COMMIT (the applier wraps the file).
--
-- 1. Cycle status is a forward-only state machine: draft -> launched -> closed -> released. Any other
--    move (backward, skip, or a no-op re-set is fine) raises. This closes the two-statement R4 bypass
--    (set status back to 'draft', change the settings, relaunch) and the closed -> launched replay that
--    would let the relay accept spent ballots again.
CREATE FUNCTION cycle_status_forward_only() RETURNS trigger LANGUAGE plpgsql
    SET search_path = pg_catalog, public, pg_temp AS $$
DECLARE
    old_rank integer := array_position(ARRAY['draft', 'launched', 'closed', 'released'], OLD.status);
    new_rank integer := array_position(ARRAY['draft', 'launched', 'closed', 'released'], NEW.status);
BEGIN
    IF NEW.status IS DISTINCT FROM OLD.status AND new_rank IS DISTINCT FROM old_rank + 1 THEN
        RAISE EXCEPTION 'cycle status moves only forward draft>launched>closed>released, not % to % (rule C3)',
            OLD.status, NEW.status;
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER cycle_status_forward_only BEFORE UPDATE ON cycle
    FOR EACH ROW EXECUTE FUNCTION cycle_status_forward_only();

-- The G6 trigger in 0005 (submission_enforce_cap) exempts draft cycles. With the state machine above a
-- cycle cannot return to draft, so a launched cycle can never fall back into that exemption.

-- 2. Key material is fixed at launch (F2). While the cycle is a draft the keys may be written freely.
--    After launch: no insert, no delete, no change of a public key or fingerprint. The one allowed change
--    is sign_private_key_enc -> NULL, which the aggregate job does when it destroys the signing keys (0004).
CREATE FUNCTION cycle_keys_frozen() RETURNS trigger LANGUAGE plpgsql
    SET search_path = pg_catalog, public, pg_temp AS $$
DECLARE
    st text;
BEGIN
    SELECT status INTO st FROM cycle WHERE id = COALESCE(NEW.cycle_id, OLD.cycle_id);
    IF st IS NULL OR st = 'draft' THEN
        RETURN COALESCE(NEW, OLD);
    END IF;
    IF TG_OP = 'INSERT' THEN
        RAISE EXCEPTION 'keys of a launched cycle cannot be added (rule F2)';
    ELSIF TG_OP = 'DELETE' THEN
        RAISE EXCEPTION 'keys of a launched cycle cannot be deleted (rule F2)';
    END IF;
    IF TG_TABLE_NAME = 'cycle_key' THEN
        IF NEW.cycle_id IS DISTINCT FROM OLD.cycle_id
           OR NEW.hpke_public_key IS DISTINCT FROM OLD.hpke_public_key
           OR NEW.hpke_fingerprint IS DISTINCT FROM OLD.hpke_fingerprint THEN
            RAISE EXCEPTION 'keys of a launched cycle are fixed (rule F2)';
        END IF;
    ELSE
        IF NEW.cycle_id IS DISTINCT FROM OLD.cycle_id
           OR NEW.role IS DISTINCT FROM OLD.role
           OR NEW.sign_public_key IS DISTINCT FROM OLD.sign_public_key
           OR NEW.sign_fingerprint IS DISTINCT FROM OLD.sign_fingerprint
           OR (NEW.sign_private_key_enc IS DISTINCT FROM OLD.sign_private_key_enc
               AND NEW.sign_private_key_enc IS NOT NULL) THEN
            RAISE EXCEPTION 'keys of a launched cycle are fixed; only the private key may be destroyed (rule F2)';
        END IF;
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER cycle_key_frozen BEFORE INSERT OR UPDATE OR DELETE ON cycle_key
    FOR EACH ROW EXECUTE FUNCTION cycle_keys_frozen();
CREATE TRIGGER cycle_role_key_frozen BEFORE INSERT OR UPDATE OR DELETE ON cycle_role_key
    FOR EACH ROW EXECUTE FUNCTION cycle_keys_frozen();

-- 3. Finding 606: every SECURITY DEFINER function gets a pinned search_path, pg_catalog first and
--    pg_temp explicit and last. ALTER keeps the bodies and grants exactly as they were.
ALTER FUNCTION relay_token_spent(bytea) SET search_path = pg_catalog, public, pg_temp;
ALTER FUNCTION destroy_cycle_spent_tokens(uuid) SET search_path = pg_catalog, public, pg_temp;
ALTER FUNCTION relay_slots_left(uuid, text, text) SET search_path = pg_catalog, public, pg_temp;
ALTER FUNCTION submission_enforce_cap() SET search_path = pg_catalog, public, pg_temp;
