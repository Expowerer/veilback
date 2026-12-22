-- Migration 0057 (TEST-ONLY holder-key bypass, "test keys"). No BEGIN/COMMIT (the applier wraps the file).
--
-- A cycle with test_keys = true has SYSTEM holders: the web app derives the three holder key pairs from the master key
-- (src/veilback/web/testkeys.py), so nobody's browser holds a key and the cycle gives no anonymity. It exists so an
-- integration run can launch and unlock a cycle without three people. Python admits it only in test/dev run mode, with the
-- deployment setting on, for a TEST cycle; this migration only makes the flag immutable after draft and teaches the two
-- directory-tied guards to skip their holder/directory check for such a cycle. Nothing here changes a cycle without the flag.

-- 1. The flag, fixed once the cycle leaves draft. A separate trigger, so cycle_lock_settings (re-created by several lanes)
-- is not touched (same shape as cycle_kind_lock, 0053).
ALTER TABLE cycle ADD COLUMN test_keys boolean NOT NULL DEFAULT false;

CREATE FUNCTION cycle_test_keys_lock() RETURNS trigger LANGUAGE plpgsql
    SET search_path = pg_catalog, public, pg_temp AS $$
BEGIN
    IF OLD.status <> 'draft' AND NEW.test_keys IS DISTINCT FROM OLD.test_keys THEN
        RAISE EXCEPTION 'the test-keys flag of a cycle is fixed once it has left draft';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER cycle_test_keys_lock BEFORE UPDATE ON cycle
    FOR EACH ROW EXECUTE FUNCTION cycle_test_keys_lock();

-- 2. unlock_share_guard: the 0046 definition, byte for byte, plus ONE branch (the second NOT EXISTS): on a test_keys cycle a
-- share is accepted for the seat's own synthetic address, still only into an open window with a published worker key.
CREATE OR REPLACE FUNCTION unlock_share_guard() RETURNS trigger LANGUAGE plpgsql
    SET search_path = pg_catalog, public, pg_temp AS $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM unlock_window w JOIN cycle_holder h ON h.cycle_id = w.cycle_id
                    WHERE w.id = NEW.window_id AND w.status = 'open' AND w.expires_at > now()
                      AND w.worker_public_key IS NOT NULL AND h.idx = NEW.idx
                      AND h.person_key IS NOT NULL
                      AND h.person_key = (SELECT d.person_key FROM directory d WHERE lower(d.work_email) = NEW.holder_email))
       AND NOT EXISTS (SELECT 1 FROM unlock_window w JOIN cycle_holder h ON h.cycle_id = w.cycle_id
                        JOIN cycle c ON c.id = w.cycle_id AND c.test_keys
                        WHERE w.id = NEW.window_id AND w.status = 'open' AND w.expires_at > now()
                          AND w.worker_public_key IS NOT NULL AND h.idx = NEW.idx AND h.email = NEW.holder_email) THEN
        RAISE EXCEPTION 'no open window with a published key for this holder (rules U3, U6)';
    END IF;
    RETURN NEW;
END $$;

-- 3. unopenable_cycles: the 0029 definition, byte for byte, plus ONE line in the `g` subquery: a test_keys cycle's
-- synthetic holders are never "gone from the directory". The leak branch is untouched. CREATE OR REPLACE keeps the grants.
CREATE OR REPLACE FUNCTION unopenable_cycles() RETURNS TABLE (cycle_id uuid, reason text, holder text)
    LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp AS $$
    SELECT c.id,
           CASE WHEN l.n >= 2 THEN 'holder_leak' ELSE 'holders_left' END,
           CASE WHEN l.n >= 2 THEN l.last_email ELSE g.first_email END
      FROM cycle c
      CROSS JOIN LATERAL (SELECT count(*) AS n, (array_agg(x.email ORDER BY x.reported_at DESC))[1] AS last_email
                            FROM holder_leak x WHERE x.cycle_id = c.id) l
      CROSS JOIN LATERAL (SELECT count(*) AS n, min(h.email) AS first_email FROM cycle_holder h
                           WHERE h.cycle_id = c.id AND NOT c.test_keys
                             AND NOT EXISTS (SELECT 1 FROM directory d WHERE lower(d.work_email) = h.email)) g
     WHERE c.status = 'closed' AND (l.n >= 2 OR g.n >= 2)
       AND NOT EXISTS (SELECT 1 FROM report r WHERE r.cycle_id = c.id)
       AND NOT EXISTS (SELECT 1 FROM published_counts p WHERE p.cycle_id = c.id AND p.destroyed > 0)
$$;

-- 4. Two audit actions (the launch choice and the test unlock). Read from the live constraint and extended, like 0055, so
-- the order of the lanes' migrations does not matter.
DO $$
DECLARE
    def text;
    newdef text;
BEGIN
    SELECT pg_get_constraintdef(oid) INTO def FROM pg_constraint
     WHERE conname = 'cycle_audit_action_check' AND conrelid = 'cycle_audit'::regclass;
    newdef := regexp_replace(def, '\]\)\)\)\s*$', ', ''launch_test_keys''::text, ''unlock_test_keys''::text])))');
    IF def IS NULL OR newdef = def THEN
        RAISE EXCEPTION 'cycle_audit_action_check has an unexpected shape: %', def;
    END IF;
    ALTER TABLE cycle_audit DROP CONSTRAINT cycle_audit_action_check;
    EXECUTE 'ALTER TABLE cycle_audit ADD CONSTRAINT cycle_audit_action_check ' || newdef;
END $$;
