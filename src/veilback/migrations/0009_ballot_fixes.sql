-- Migration 0009 (RULES B8, D1, F8). No BEGIN/COMMIT (the applier wraps the file).
--
-- 1. B8: the issuance row keeps the SHA-256 of the blinded message, so a retry with the same blinded message
--    gets the same signature back and a different one is refused (D1). The hash is of the blinded value only,
--    which the relay never sees (it receives the unblinded message), so it adds no link (B2). Rows from before
--    this migration have NULL and never match: they stay "already issued".
ALTER TABLE issuance ADD COLUMN blinded_hash bytea
    CONSTRAINT issuance_blinded_hash_len CHECK (blinded_hash IS NULL OR octet_length(blinded_hash) = 32);

-- 2. F8: the time the cycle is planned to close, shown on the answer form. Information only: the close itself is
--    the status step (C3). NULL = no time announced.
ALTER TABLE cycle ADD COLUMN closes_at timestamptz;
