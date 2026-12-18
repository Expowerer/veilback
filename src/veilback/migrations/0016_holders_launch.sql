-- Migration 0016 (launch-reminders, rules K2-K4, K7). No BEGIN/COMMIT
-- (the applier wraps the file). UNLOCK, RECEIPT and CALREL read these tables; names and columns are fixed here.
--
-- holder_key: a key holder's registered X25519 PUBLIC key (K2). Only the public half exists on the server. A key is
-- "active" once the holder re-selected the downloaded file and the browser matched it (K3 -> verified_at), until revoked
-- (K8). One active key per person; a pending (unverified) key is replaced by the next registration.
CREATE TABLE holder_key (
    email       text NOT NULL CHECK (email = lower(email)),
    public_key  bytea NOT NULL CHECK (octet_length(public_key) = 32),
    fingerprint text NOT NULL CHECK (fingerprint ~ '^[0-9a-f]{64}$'),   -- full SHA-256 hex of public_key
    created_at  timestamptz NOT NULL DEFAULT now(),
    verified_at timestamptz,
    revoked_at  timestamptz,
    PRIMARY KEY (email, fingerprint)
);
CREATE UNIQUE INDEX holder_key_one_active ON holder_key (email) WHERE verified_at IS NOT NULL AND revoked_at IS NULL;
GRANT SELECT, INSERT, UPDATE, DELETE ON holder_key TO surveys_web;

-- cycle_holder: the 3 holders frozen at launch, a copy of their public keys (K7).
CREATE TABLE cycle_holder (
    cycle_id    uuid NOT NULL REFERENCES cycle (id),
    idx         smallint NOT NULL CHECK (idx BETWEEN 1 AND 3),
    email       text NOT NULL CHECK (email = lower(email)),
    public_key  bytea NOT NULL CHECK (octet_length(public_key) = 32),
    fingerprint text NOT NULL CHECK (fingerprint ~ '^[0-9a-f]{64}$'),
    PRIMARY KEY (cycle_id, idx),
    UNIQUE (cycle_id, email)
);
GRANT SELECT, INSERT ON cycle_holder TO surveys_web;

-- wrapped_share: one Shamir share per holder, HPKE-encrypted to that holder's public key (K4). Plaintext never stored.
-- surveys_web may read it (the ciphertext is useless without the holder's file); the aggregate job deletes it with the
-- rest of the cycle's secrets (J5, destroy_cycle_data).
CREATE TABLE wrapped_share (
    cycle_id   uuid NOT NULL,
    idx        smallint NOT NULL,
    ciphertext bytea NOT NULL,
    PRIMARY KEY (cycle_id, idx),
    FOREIGN KEY (cycle_id, idx) REFERENCES cycle_holder (cycle_id, idx)
);
GRANT SELECT, INSERT ON wrapped_share TO surveys_web;
GRANT SELECT (cycle_id, idx), DELETE ON wrapped_share TO surveys_aggregate;

-- reminder_record: the "Нагадати" click is RECORD-ONLY in the POC (no mail, no Teams): one row per recipient per click.
CREATE TABLE reminder_record (
    id           bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    cycle_id     uuid NOT NULL REFERENCES cycle (id),
    recipient    text NOT NULL,
    requested_by text NOT NULL,
    created_at   timestamptz NOT NULL DEFAULT now()
);
GRANT SELECT, INSERT ON reminder_record TO surveys_web;
GRANT USAGE ON SEQUENCE reminder_record_id_seq TO surveys_web;
