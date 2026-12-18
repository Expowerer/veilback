-- Migration 0043 (amends migration 0039). No BEGIN/COMMIT (the applier wraps the file).
--
-- 0039 let surveys_web set revoked_at / superseded_at on ANY verified key, so one holder's session (or the bare DB
-- credential) could knock another holder out of the launch candidates and skip the K14 leak flagging (DoS only).
-- Fix, narrowest: a retire proof. At K3 verify the web app stores retire_hash = sha256(proof) where
-- proof = HMAC(key derived from the master key, email|fingerprint). Retiring a VERIFIED key as surveys_web
-- (revoked_at or superseded_at NULL -> value) needs the preimage in retire_proof; the trigger checks it and wipes it.
-- A DB-credential holder sees only the hash and has no master key, so cannot retire another holder's key; the app
-- derives the proof only for the signed-in holder's own email. Rows verified before this migration have no hash and
-- become un-retirable by surveys_web (no holder exists on dev/prod yet: re-verify, see 0039).
ALTER TABLE holder_key ADD COLUMN retire_hash bytea CHECK (retire_hash IS NULL OR octet_length(retire_hash) = 32);
ALTER TABLE holder_key ADD COLUMN retire_proof bytea;

CREATE OR REPLACE FUNCTION holder_key_guard() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP = 'INSERT' THEN
        IF current_user = 'surveys_web' AND (NEW.verified_at IS NOT NULL OR NEW.revoked_at IS NOT NULL
                                             OR NEW.superseded_at IS NOT NULL OR NEW.mac IS NOT NULL
                                             OR NEW.retire_hash IS NOT NULL OR NEW.retire_proof IS NOT NULL) THEN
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
           OR (OLD.mac IS NOT NULL AND NEW.mac IS DISTINCT FROM OLD.mac)
           OR (OLD.retire_hash IS NOT NULL AND NEW.retire_hash IS DISTINCT FROM OLD.retire_hash) THEN
            RAISE EXCEPTION 'holder_key: verified/revoked/superseded/mac are set once (rule K13)' USING ERRCODE = 'check_violation';
        END IF;
        IF current_user = 'surveys_web' THEN
            IF OLD.verified_at IS NULL AND NEW.verified_at IS NOT NULL AND NEW.retire_hash IS NULL THEN
                RAISE EXCEPTION 'holder_key: a verified key carries its retire hash (rule K13)' USING ERRCODE = 'check_violation';
            END IF;
            IF OLD.verified_at IS NOT NULL
               AND ((OLD.revoked_at IS NULL AND NEW.revoked_at IS NOT NULL)
                    OR (OLD.superseded_at IS NULL AND NEW.superseded_at IS NOT NULL))
               AND (NEW.retire_proof IS NULL OR OLD.retire_hash IS NULL OR sha256(NEW.retire_proof) <> OLD.retire_hash) THEN
                RAISE EXCEPTION 'holder_key: only the key''s own holder can retire it (rule K13)' USING ERRCODE = 'check_violation';
            END IF;
        END IF;
        NEW.retire_proof := NULL;
        RETURN NEW;
    END IF;
    IF OLD.verified_at IS NOT NULL THEN
        RAISE EXCEPTION 'holder_key: a verified key is never deleted (rule K13)' USING ERRCODE = 'check_violation';
    END IF;
    RETURN OLD;
END $$;

GRANT UPDATE (retire_hash, retire_proof) ON holder_key TO surveys_web;
