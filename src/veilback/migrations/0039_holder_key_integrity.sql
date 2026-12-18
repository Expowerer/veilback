-- Migration 0039 (RULES K3, K7, K13; the derived holder_key MAC). No BEGIN/COMMIT
-- (the applier wraps the file).
--
-- Before this, surveys_web could INSERT/UPDATE/DELETE holder_key freely: register a "verified" key for any email or swap a
-- holder's public key, and the launch then wrapped Shamir shares to the attacker's key. Now:
--   * `mac` = HMAC-SHA256 over (email, fingerprint, public_key), written by the web app at K3 verify with a key derived from
--     the master key (veilback/web/holders.py). The launch refuses a holder whose mac is NULL or wrong. A DB-credential
--     holder has no master key, so cannot produce one.
--   * triggers: email/public_key/fingerprint never change; verified_at/revoked_at/superseded_at/mac only NULL -> value;
--     a verified row is never deleted; surveys_web inserts only unverified rows (those four NULL).
--   * grants: UPDATE only on those four columns.
-- NO BACKFILL: no holder is registered on dev yet and prod has no surveys. A row without a mac is simply not launchable;
-- the holder verifies again (K3) to get one.
ALTER TABLE holder_key ADD COLUMN mac bytea CHECK (mac IS NULL OR octet_length(mac) = 32);

CREATE FUNCTION holder_key_guard() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP = 'INSERT' THEN
        IF current_user = 'surveys_web' AND (NEW.verified_at IS NOT NULL OR NEW.revoked_at IS NOT NULL
                                             OR NEW.superseded_at IS NOT NULL OR NEW.mac IS NOT NULL) THEN
            RAISE EXCEPTION 'holder_key: a new key starts unverified (rule K3)' USING ERRCODE = 'check_violation';
        END IF;
        RETURN NEW;
    ELSIF TG_OP = 'UPDATE' THEN
        IF NEW.email IS DISTINCT FROM OLD.email OR NEW.public_key IS DISTINCT FROM OLD.public_key
           OR NEW.fingerprint IS DISTINCT FROM OLD.fingerprint THEN
            RAISE EXCEPTION 'holder_key: email, public key and fingerprint never change (rule K7)' USING ERRCODE = 'check_violation';
        END IF;
        IF (OLD.verified_at IS NOT NULL AND NEW.verified_at IS DISTINCT FROM OLD.verified_at)
           OR (OLD.revoked_at IS NOT NULL AND NEW.revoked_at IS DISTINCT FROM OLD.revoked_at)
           OR (OLD.superseded_at IS NOT NULL AND NEW.superseded_at IS DISTINCT FROM OLD.superseded_at)
           OR (OLD.mac IS NOT NULL AND NEW.mac IS DISTINCT FROM OLD.mac) THEN
            RAISE EXCEPTION 'holder_key: verified/revoked/superseded/mac are set once (rule K13)' USING ERRCODE = 'check_violation';
        END IF;
        RETURN NEW;
    END IF;
    IF OLD.verified_at IS NOT NULL THEN
        RAISE EXCEPTION 'holder_key: a verified key is never deleted (rule K13)' USING ERRCODE = 'check_violation';
    END IF;
    RETURN OLD;
END $$;

CREATE TRIGGER holder_key_guard BEFORE INSERT OR UPDATE OR DELETE ON holder_key
    FOR EACH ROW EXECUTE FUNCTION holder_key_guard();

REVOKE UPDATE ON holder_key FROM surveys_web;
GRANT UPDATE (verified_at, revoked_at, superseded_at, mac) ON holder_key TO surveys_web;
