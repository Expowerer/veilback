-- Migration 0045 (stable person identity). No BEGIN/COMMIT (the applier wraps the file).
--
-- A person is no longer "whoever holds this address". Three keys, none of them an address:
--   * account id: (Entra tenant id, immutable `oid`; `sub` only when the ID token has no oid) -> `person_identity`.
--     Written once, at the first sign-in that matches exactly one directory row, by `bind_identity()` only.
--   * person_key: the opaque key of one directory person. It outlives an address change: the directory sync maps the
--     source system's immutable record id to it (`person_source`), so a rename keeps the key and a reused address
--     (a different record) gets a new one.
--   * rights and history (grants, report access, holder seat) are stored against person_key. A row whose key is
--     NULL or no longer the key of the person at that address grants nothing until it is bound.
-- Anonymity design untouched: nothing here touches ballot, submission, spent-token or answer tables.

ALTER TABLE directory ADD COLUMN person_key text;
CREATE UNIQUE INDEX directory_person_key_uniq ON directory (person_key) WHERE person_key IS NOT NULL;

-- Backfill, rule: a directory row (one per address, PK) gets the provisional key 'legacy:<address>'. The first sync
-- after this migration replaces a provisional key by the real one ONLY when the source record for that address is
-- unique (no other record, active or not, ever used the address); otherwise the person gets a new key and the old
-- rows stay with the provisional key (no person holds it: no rights). The adopted key keeps its text; what makes a key
-- confirmed is its row in `person_source`, and nobody can sign in on an unconfirmed key.
UPDATE directory SET person_key = 'legacy:' || lower(work_email);

CREATE TABLE person_source (
    source_id  text PRIMARY KEY,
    person_key text NOT NULL UNIQUE,
    created_at timestamptz NOT NULL DEFAULT now()
);
GRANT SELECT, INSERT ON person_source TO surveys_sync;

CREATE TABLE person_identity (
    tenant_id  text NOT NULL,
    account_id text NOT NULL,
    person_key text NOT NULL UNIQUE,   -- one account per person, one person per account
    bound_at   timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (tenant_id, account_id)
);
GRANT SELECT ON person_identity TO surveys_web, surveys_sync;  -- written only by bind_identity() (definer)

-- Sign-in binding. Returns the person's current directory row, or nothing:
--   already bound account -> its person, if still in the directory (follows a rename);
--   unbound account       -> binds to the directory row with this address when that person has no account yet.
-- An address whose person already has a different account (reused address, second tenant, second account) is
-- REFUSED, never re-bound: that person must be unbound by HR first.
CREATE FUNCTION bind_identity(p_tenant text, p_account text, p_email text)
RETURNS TABLE (work_email text, display_name text, person_key text)
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp AS $$
DECLARE k text;
BEGIN
    SELECT i.person_key INTO k FROM person_identity i WHERE i.tenant_id = p_tenant AND i.account_id = p_account;
    IF k IS NULL THEN
        SELECT d.person_key INTO k FROM directory d
         WHERE lower(d.work_email) = lower(p_email)
           AND EXISTS (SELECT 1 FROM person_source s WHERE s.person_key = d.person_key);  -- provisional key: no binding yet
        IF k IS NULL OR EXISTS (SELECT 1 FROM person_identity i WHERE i.person_key = k) THEN
            RETURN;
        END IF;
        INSERT INTO person_identity (tenant_id, account_id, person_key) VALUES (p_tenant, p_account, k);
    END IF;
    RETURN QUERY SELECT d.work_email, d.display_name, d.person_key FROM directory d WHERE d.person_key = k;
END $$;
REVOKE ALL ON FUNCTION bind_identity(text, text, text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION bind_identity(text, text, text) TO surveys_web;

-- Per-request: the current address of a bound account (None = person left or never bound).
CREATE FUNCTION identity_email(p_tenant text, p_account text) RETURNS text
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp AS $$
    SELECT d.work_email FROM person_identity i JOIN directory d ON d.person_key = i.person_key
     WHERE i.tenant_id = p_tenant AND i.account_id = p_account
$$;
REVOKE ALL ON FUNCTION identity_email(text, text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION identity_email(text, text) TO surveys_web;

-- Grants: bound to the person that held the address when the grant was synced.
ALTER TABLE directory_grant ADD COLUMN person_key text;
UPDATE directory_grant g SET person_key = d.person_key FROM directory d WHERE lower(d.work_email) = lower(g.email);

-- Ambiguous / unusable source records are reported, never given rights.
ALTER TABLE directory_mismatch DROP CONSTRAINT directory_mismatch_reason_check;
ALTER TABLE directory_mismatch ADD CONSTRAINT directory_mismatch_reason_check CHECK (reason IN (
    'never_signed_in', 'ambiguous_address', 'no_source_id'));

-- Reports: reviewee and access manager are recorded as persons at release (the address is only display).
ALTER TABLE report ADD COLUMN reviewee_person text;
ALTER TABLE report ADD COLUMN access_manager_person text;
UPDATE report r SET reviewee_person = (SELECT d.person_key FROM directory d WHERE lower(d.work_email) = lower(r.reviewee)),
                    access_manager_person = (SELECT d.person_key FROM directory d WHERE lower(d.work_email) = r.access_manager)
 WHERE r.released_at IS NOT NULL;

CREATE FUNCTION report_release_person() RETURNS trigger LANGUAGE plpgsql
    SET search_path = pg_catalog, public, pg_temp AS $$
BEGIN
    NEW.reviewee_person := (SELECT d.person_key FROM directory d WHERE lower(d.work_email) = lower(NEW.reviewee));
    NEW.access_manager_person := (SELECT d.person_key FROM directory d WHERE lower(d.work_email) = NEW.access_manager);
    RETURN NEW;
END $$;
-- Fires after report_release_access (same event, name order), which has just set NEW.access_manager.
CREATE TRIGGER report_release_person BEFORE UPDATE OF released_at ON report
    FOR EACH ROW WHEN (OLD.released_at IS NULL AND NEW.released_at IS NOT NULL)
    EXECUTE FUNCTION report_release_person();

-- Holder seat: the person frozen at launch. A reused address does not inherit the seat.
ALTER TABLE cycle_holder ADD COLUMN person_key text;
UPDATE cycle_holder h SET person_key = (SELECT d.person_key FROM directory d WHERE lower(d.work_email) = h.email);

CREATE FUNCTION cycle_holder_person() RETURNS trigger LANGUAGE plpgsql
    SET search_path = pg_catalog, public, pg_temp AS $$
BEGIN
    NEW.person_key := (SELECT d.person_key FROM directory d WHERE lower(d.work_email) = NEW.email);
    RETURN NEW;
END $$;
CREATE TRIGGER cycle_holder_person BEFORE INSERT ON cycle_holder
    FOR EACH ROW EXECUTE FUNCTION cycle_holder_person();

-- U3/U6: the share is accepted only from the PERSON seated at launch (not whoever holds the address now).
CREATE OR REPLACE FUNCTION unlock_share_guard() RETURNS trigger LANGUAGE plpgsql
    SET search_path = pg_catalog, public, pg_temp AS $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM unlock_window w JOIN cycle_holder h ON h.cycle_id = w.cycle_id
                    WHERE w.id = NEW.window_id AND w.status = 'open' AND w.expires_at > now()
                      AND w.worker_public_key IS NOT NULL AND h.idx = NEW.idx
                      AND h.person_key IS NOT NULL
                      AND h.person_key = (SELECT d.person_key FROM directory d WHERE lower(d.work_email) = NEW.holder_email)) THEN
        RAISE EXCEPTION 'no open window with a published key for this holder (rules U3, U6)';
    END IF;
    RETURN NEW;
END $$;
