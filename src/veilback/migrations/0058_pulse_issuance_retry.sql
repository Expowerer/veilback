-- Migration 0058 (pulse waves: retry of a lost issuance response). No BEGIN/COMMIT (the applier wraps the file).
--
-- 1. pulse_issuance.blinded_hash = SHA-256 of the BLINDED message that was signed (the pulse twin of issuance.blinded_hash,
--    0009). A repeated request with the same blinded message gets the same signature (RSA signing is deterministic); any
--    other message stays refused (P21), so nobody can obtain signatures on two messages. Rows from before this
--    migration have no hash and stay refused.
--
--    Why this is no link between person and ballot: the blinded message is z = m * r^e' mod n, with r random, made in the
--    browser and never sent. r -> r^e' is a permutation for a well-formed key, so for EVERY ballot of the wave there is an
--    r that turns it into this z: z (and so its hash) fits all ballots equally well, even with the signing key in hand.
--    The server saw z at issuance anyway; the relay only ever sees the unblinded message and signature.
--    What WOULD break it: storing or logging next to the person the blinding factor r (or its inverse), the prepared
--    message, its nonce, or the unblinded signature; a browser with predictable randomness; a time or order column that
--    can be matched with arrivals at the relay. Never add any of these.
--
-- 2. Deletion point: the hash is only needed while ballots are issued, so it is cleared in the transaction that takes the
--    wave out of `launched`, whichever code path closes it. The rows themselves still go at aggregation (P16).

ALTER TABLE pulse_issuance ADD COLUMN blinded_hash bytea
    CONSTRAINT pulse_issuance_blinded_hash_len CHECK (blinded_hash IS NULL OR octet_length(blinded_hash) = 32);

-- The 0054 body with one exception to "never changed": clearing the hash once the wave no longer issues ballots.
CREATE OR REPLACE FUNCTION pulse_roster_guard() RETURNS trigger LANGUAGE plpgsql
    SET search_path = pg_catalog, public, pg_temp AS $$
DECLARE
    st text;
BEGIN
    SELECT c.status INTO st FROM cycle c WHERE c.id = COALESCE(NEW.cycle_id, OLD.cycle_id);
    IF TG_OP = 'UPDATE' THEN
        IF TG_TABLE_NAME = 'pulse_issuance' AND st IN ('closed', 'released', 'abandoned') THEN
            IF NEW.blinded_hash IS NULL AND (NEW.cycle_id, NEW.person_key) = (OLD.cycle_id, OLD.person_key) THEN
                RETURN NEW;
            END IF;
        END IF;
        RAISE EXCEPTION 'a pulse roster row is never changed (pulse rules P1, P21)';
    END IF;
    IF TG_OP = 'INSERT' THEN
        IF TG_TABLE_NAME = 'pulse_audience' AND st IS DISTINCT FROM 'draft' THEN
            RAISE EXCEPTION 'the audience is written before launch and frozen after it (pulse rule P1)';
        ELSIF TG_TABLE_NAME = 'pulse_issuance' AND st IS DISTINCT FROM 'launched' THEN
            RAISE EXCEPTION 'a ballot is issued only while the wave is launched (pulse rule P21)';
        END IF;
        RETURN NEW;
    END IF;
    IF st IS NULL OR st NOT IN ('closed', 'released', 'abandoned') THEN
        RAISE EXCEPTION 'roster rows are deleted only after the wave has closed (pulse rule P16)';
    END IF;
    RETURN OLD;
END $$;

-- Definer: no role gets UPDATE on the roster. The issuing transaction holds a share lock on the cycle row, so no hash
-- can be inserted behind this update.
CREATE FUNCTION pulse_clear_blinded_hash() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER
    SET search_path = pg_catalog, public, pg_temp AS $$
BEGIN
    UPDATE pulse_issuance SET blinded_hash = NULL WHERE cycle_id = NEW.id AND blinded_hash IS NOT NULL;
    RETURN NULL;
END $$;
REVOKE ALL ON FUNCTION pulse_clear_blinded_hash() FROM PUBLIC;
CREATE TRIGGER pulse_clear_blinded_hash AFTER UPDATE OF status ON cycle
    FOR EACH ROW WHEN (NEW.kind = 'pulse' AND OLD.status = 'launched' AND NEW.status <> 'launched')
    EXECUTE FUNCTION pulse_clear_blinded_hash();
