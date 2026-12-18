-- Migration 0021 (unlock-holders, rules U1, U2, U5-U9). No BEGIN/COMMIT
-- (the applier wraps the file). TEST cycles only in the POC; not security audited.
--
-- unlock_window: one 48 h window per unlock attempt (U1). Only surveys_aggregate (the worker) can write the window's
-- one-time public key and fingerprint (U2); surveys_web opens and cancels windows and reads the key for the holder page.
CREATE TABLE unlock_window (
    id                 uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    cycle_id           uuid NOT NULL REFERENCES cycle (id),
    opened_by          text NOT NULL,
    opened_at          timestamptz NOT NULL DEFAULT now(),
    expires_at         timestamptz NOT NULL DEFAULT now() + interval '48 hours',
    status             text NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'expired', 'cancelled', 'done', 'refused')),
    worker_public_key  bytea CHECK (worker_public_key IS NULL OR octet_length(worker_public_key) = 32),
    worker_fingerprint text CHECK (worker_fingerprint IS NULL OR worker_fingerprint ~ '^[0-9a-f]{64}$'),
    result_message     text CHECK (result_message IS NULL OR length(result_message) <= 200)  -- fixed text only (U8)
);
CREATE UNIQUE INDEX unlock_window_one_open ON unlock_window (cycle_id) WHERE status = 'open';  -- U1

-- U1: a window opens only for a closed cycle whose relay close flush is done (G7 marker).
CREATE FUNCTION unlock_window_guard() RETURNS trigger LANGUAGE plpgsql
    SET search_path = pg_catalog, public, pg_temp AS $$
BEGIN
    IF TG_OP = 'INSERT' THEN
        IF NOT EXISTS (SELECT 1 FROM cycle WHERE id = NEW.cycle_id AND status = 'closed')
           OR NOT EXISTS (SELECT 1 FROM cycle_flushed WHERE cycle_id = NEW.cycle_id) THEN
            RAISE EXCEPTION 'an unlock window needs a closed cycle with the G7 close marker (rule U1)';
        END IF;
        IF NEW.expires_at > now() + interval '48 hours 1 minute' THEN
            RAISE EXCEPTION 'an unlock window lasts at most 48 h (rule U1)';
        END IF;
    ELSE
        IF OLD.status <> 'open' AND NEW.status IS DISTINCT FROM OLD.status THEN
            RAISE EXCEPTION 'a finished unlock window cannot change (rule U1)';
        END IF;
        IF current_user = 'surveys_web' AND NEW.status NOT IN ('open', 'expired', 'cancelled') THEN
            RAISE EXCEPTION 'the web role can only expire or cancel a window (rule U2)';
        END IF;
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER unlock_window_guard BEFORE INSERT OR UPDATE ON unlock_window
    FOR EACH ROW EXECUTE FUNCTION unlock_window_guard();

GRANT SELECT ON unlock_window TO surveys_web, surveys_aggregate;
GRANT INSERT (cycle_id, opened_by) ON unlock_window TO surveys_web;  -- never the key columns (U2)
GRANT UPDATE (status) ON unlock_window TO surveys_web;
GRANT UPDATE (status, worker_public_key, worker_fingerprint, result_message) ON unlock_window TO surveys_aggregate;

-- unlock_share: one holder's share, HPKE-encrypted in the browser to the window's one-time key (U5). The web role inserts
-- it once per holder per window (U6) and can read everything but the ciphertext; only the worker reads and deletes it (U7).
CREATE TABLE unlock_share (
    window_id    uuid NOT NULL REFERENCES unlock_window (id),
    idx          smallint NOT NULL CHECK (idx BETWEEN 1 AND 3),
    holder_email text NOT NULL CHECK (holder_email = lower(holder_email)),
    ciphertext   bytea NOT NULL CHECK (octet_length(ciphertext) BETWEEN 50 AND 1024),
    received_at  timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (window_id, idx),
    UNIQUE (window_id, holder_email)
);

-- U3/U6: only the holder named for that index at launch, only into an open, unexpired window whose key is published.
CREATE FUNCTION unlock_share_guard() RETURNS trigger LANGUAGE plpgsql
    SET search_path = pg_catalog, public, pg_temp AS $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM unlock_window w JOIN cycle_holder h ON h.cycle_id = w.cycle_id
                    WHERE w.id = NEW.window_id AND w.status = 'open' AND w.expires_at > now()
                      AND w.worker_public_key IS NOT NULL AND h.idx = NEW.idx AND h.email = NEW.holder_email) THEN
        RAISE EXCEPTION 'no open window with a published key for this holder (rules U3, U6)';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER unlock_share_guard BEFORE INSERT ON unlock_share
    FOR EACH ROW EXECUTE FUNCTION unlock_share_guard();

GRANT SELECT (window_id, idx, holder_email, received_at), INSERT, DELETE ON unlock_share TO surveys_web;
GRANT SELECT, DELETE ON unlock_share TO surveys_aggregate;

-- U9: the worker writes its own audit rows (expired / run result); fixed text, never key material.
GRANT INSERT ON cycle_audit TO surveys_aggregate;
GRANT USAGE ON SEQUENCE cycle_audit_id_seq TO surveys_aggregate;
