-- Migration 0032 (target commitment, N1-N6; RULES B2, B6, G2, G6, J3, J6, J8, U1, U1a). No BEGIN/COMMIT (the applier
-- wraps the file in one transaction).
--
-- 1. submission names no target any more: (id, cycle_id, target_commit, ciphertext). target_commit = SHA-256 of the
--    canonical cycle|reviewee|role info and a salt that lives only inside the encrypted payload (veilback/core/answer_schema.py).
-- 2. The G6 cap goes (it needed reviewee x role in storage): relay_slots_left, submission_enforce_cap. J6 runs after decryption.
--    relay_token_spent goes too (N3: the relay keeps a per-cycle token set in memory and ON CONFLICT covers replays).
-- 3. issuance.issued_at goes (a real timestamp next to who/whom).
-- 4. U1a: a cycle's rows are reshuffled (random order, new ids, one transaction) before an unlock window; the marker
--    cycle_reshuffled is required by the window trigger (U1) and by the aggregate job (J1).
--
-- Refuses to run while any submission exists: there is no live data, and old rows cannot be given a commitment.
DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM submission) THEN
        RAISE EXCEPTION 'migration 0032 needs an empty submission table: aggregate or abandon the cycles first';
    END IF;
END $$;

DROP TRIGGER submission_enforce_cap ON submission;
DROP FUNCTION submission_enforce_cap();
DROP FUNCTION relay_slots_left(uuid, text, text);
DROP FUNCTION relay_token_spent(bytea);

ALTER TABLE submission DROP COLUMN reviewee, DROP COLUMN role;
ALTER TABLE submission ADD COLUMN target_commit bytea NOT NULL CHECK (octet_length(target_commit) = 32);
ALTER TABLE issuance DROP COLUMN issued_at;

-- U1a. cycle_reshuffled: the marker. reshuffle_guard: no grant to any role; it exists only inside the reshuffle
-- transaction and tells the G7 refusal trigger that this insert is the function's own rewrite.
CREATE TABLE cycle_reshuffled (cycle_id uuid PRIMARY KEY REFERENCES cycle (id));
GRANT SELECT ON cycle_reshuffled TO surveys_web, surveys_aggregate;
CREATE TABLE reshuffle_guard (cycle_id uuid PRIMARY KEY);

CREATE OR REPLACE FUNCTION refuse_flushed_cycle() RETURNS trigger
    LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp AS $$
BEGIN
    IF TG_TABLE_NAME = 'submission' AND EXISTS (SELECT 1 FROM reshuffle_guard WHERE cycle_id = NEW.cycle_id) THEN
        RETURN NEW;  -- U1a: the reshuffle function re-inserting the cycle's own rows
    END IF;
    IF EXISTS (SELECT 1 FROM cycle_flushed WHERE cycle_id = NEW.cycle_id) THEN
        RAISE EXCEPTION 'cycle already flushed, no more answers (rule G7)' USING ERRCODE = 'SV002';
    END IF;
    RETURN NEW;
END $$;

-- N1: rewrite every submission row of the cycle in one transaction: delete, then insert in random order with a new
-- random id. All new rows carry this one transaction id; the old versions stay until VACUUM FULL.
CREATE FUNCTION reshuffle_cycle_submissions(p_cycle uuid) RETURNS integer
    LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp AS $$
DECLARE
    n integer;
BEGIN
    IF NOT EXISTS (SELECT 1 FROM cycle WHERE id = p_cycle AND status = 'closed')
       OR NOT EXISTS (SELECT 1 FROM cycle_flushed WHERE cycle_id = p_cycle) THEN
        RAISE EXCEPTION 'a reshuffle needs a closed cycle with the G7 close marker (rule U1a)';
    END IF;
    IF EXISTS (SELECT 1 FROM cycle_reshuffled WHERE cycle_id = p_cycle) THEN
        RAISE EXCEPTION 'this cycle is already reshuffled (rule U1a)';
    END IF;
    INSERT INTO reshuffle_guard (cycle_id) VALUES (p_cycle);
    WITH old AS (DELETE FROM submission WHERE cycle_id = p_cycle RETURNING target_commit, ciphertext)
    INSERT INTO submission (id, cycle_id, target_commit, ciphertext)
    SELECT gen_random_uuid(), p_cycle, target_commit, ciphertext FROM old ORDER BY gen_random_uuid();
    GET DIAGNOSTICS n = ROW_COUNT;
    DELETE FROM reshuffle_guard WHERE cycle_id = p_cycle;
    INSERT INTO cycle_reshuffled (cycle_id) VALUES (p_cycle);
    RETURN n;
END $$;
REVOKE ALL ON FUNCTION reshuffle_cycle_submissions(uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION reshuffle_cycle_submissions(uuid) TO surveys_aggregate;

CREATE OR REPLACE FUNCTION unlock_window_guard() RETURNS trigger LANGUAGE plpgsql
    SET search_path = pg_catalog, public, pg_temp AS $$
BEGIN
    IF TG_OP = 'INSERT' THEN
        IF NOT EXISTS (SELECT 1 FROM cycle WHERE id = NEW.cycle_id AND status = 'closed')
           OR NOT EXISTS (SELECT 1 FROM cycle_flushed WHERE cycle_id = NEW.cycle_id) THEN
            RAISE EXCEPTION 'an unlock window needs a closed cycle with the G7 close marker (rule U1)';
        END IF;
        IF NOT EXISTS (SELECT 1 FROM cycle_reshuffled WHERE cycle_id = NEW.cycle_id) THEN
            RAISE EXCEPTION 'an unlock window needs the cycle reshuffled first (rule U1a)';
        END IF;
        IF EXISTS (SELECT 1 FROM report WHERE cycle_id = NEW.cycle_id)
           OR EXISTS (SELECT 1 FROM published_counts WHERE cycle_id = NEW.cycle_id AND destroyed > 0) THEN
            RAISE EXCEPTION 'this cycle is already aggregated; no unlock window (rule U1)';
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
