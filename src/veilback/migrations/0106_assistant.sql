-- Migration 0106. No BEGIN/COMMIT (the applier wraps the file).
--
-- A person's own assistant may read the scores that person sees (docs/assistant.md). Additive only.

-- The per-cycle switch: off for every cycle made before this, frozen at launch like the other visibility settings.
ALTER TABLE cycle ADD COLUMN assistant_access boolean NOT NULL DEFAULT false;

CREATE FUNCTION cycle_assistant_draft_only() RETURNS trigger LANGUAGE plpgsql SET search_path = pg_catalog, public, pg_temp AS $$
BEGIN
    IF NEW.assistant_access IS DISTINCT FROM OLD.assistant_access AND OLD.status <> 'draft' THEN
        RAISE EXCEPTION 'the assistant switch of a cycle changes only while it is a draft (rule R4)';
    END IF;
    RETURN NEW;
END $$;
REVOKE ALL ON FUNCTION cycle_assistant_draft_only() FROM PUBLIC;
CREATE TRIGGER cycle_assistant_draft_only BEFORE UPDATE OF assistant_access ON cycle
    FOR EACH ROW EXECUTE FUNCTION cycle_assistant_draft_only();

-- view_as.cycle is `SELECT *`, expanded when the view was made: repeat it after adding a column (see 0061).
CREATE OR REPLACE VIEW view_as.cycle AS SELECT * FROM public.cycle;

-- One personal connection. No right is stored here: rights are read on every call. Only the hash of the secret.
CREATE TABLE assistant_connection (
    id           uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    person_key   text NOT NULL,
    tenant_id    text,  -- the signed-in account it was made with (NULL only for the test-mode sign-in)
    account_id   text,
    name         text NOT NULL CHECK (length(name) BETWEEN 1 AND 100),
    secret_hash  bytea NOT NULL UNIQUE CHECK (octet_length(secret_hash) = 32),
    created_at   timestamptz NOT NULL DEFAULT now(),
    expires_at   timestamptz NOT NULL,
    last_used_at timestamptz,
    revoked_at   timestamptz,
    CONSTRAINT assistant_connection_90_days CHECK (expires_at <= created_at + interval '90 days')
);
CREATE INDEX assistant_connection_person ON assistant_connection (person_key);
GRANT SELECT, INSERT ON assistant_connection TO surveys_web;
GRANT UPDATE (last_used_at, revoked_at) ON assistant_connection TO surveys_web;
