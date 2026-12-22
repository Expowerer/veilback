-- Migration 0059 (a real 360 run). No BEGIN/COMMIT (the applier wraps the file). Expand-only.
--
-- `cycle.real_run` is the one stored fact "this cycle was launched as a real one". The launch step writes it in the launch
-- transaction and it never changes after draft; every later step (close, unlock, results, receipts, the jobs) follows it and
-- not the cycle's name. The run mode and the deployment setting stay outside the database (core/run_mode.py, as in 0055):
-- the database cannot know them, so it refuses a real launch whose STATE is wrong, not one from a wrongly configured process.
-- Nothing here changes what a cycle without the flag accepts, except the person match of section 5.

-- 1. The flag. Test keys give no anonymity and a pulse wave has its own rules: neither can ever be a real run.
ALTER TABLE cycle ADD COLUMN real_run boolean NOT NULL DEFAULT false;
ALTER TABLE cycle ADD CONSTRAINT cycle_real_run_not_test_keys CHECK (NOT (real_run AND test_keys));
ALTER TABLE cycle ADD CONSTRAINT cycle_real_run_not_pulse CHECK (NOT (real_run AND kind = 'pulse'));

CREATE FUNCTION cycle_real_run_lock() RETURNS trigger LANGUAGE plpgsql
    SET search_path = pg_catalog, public, pg_temp AS $$
BEGIN
    IF OLD.status <> 'draft' AND NEW.real_run IS DISTINCT FROM OLD.real_run THEN
        RAISE EXCEPTION 'the real-run flag of a cycle is fixed once it has left draft';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER cycle_real_run_lock BEFORE UPDATE ON cycle
    FOR EACH ROW EXECUTE FUNCTION cycle_real_run_lock();

-- 2. The launch check. The launch step flips the status before it writes holders and shares, so the state is read at COMMIT
-- (or earlier, if the transaction asks for it with SET CONSTRAINTS: seats, shares, keys and questions of a launched cycle are
-- already fixed for the web role, so that gives it nothing it could not do after the commit). A failure rolls the whole launch back. Definer: the check must see every row whatever the caller may read.
-- Every refusal has SQLSTATE 'SV301' and a fixed code in DETAIL (`diag.message_detail` in psycopg); no message names a person.
CREATE FUNCTION real_run_launch_check() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER
    SET search_path = pg_catalog, public, pg_temp AS $$
DECLARE
    c   cycle%ROWTYPE;
    bad text;
BEGIN
    SELECT * INTO c FROM cycle WHERE id = NEW.id;
    IF NOT FOUND THEN
        RETURN NULL;
    END IF;
    bad := CASE
        WHEN c.status <> 'launched' OR NOT c.real_run THEN 'status'
        WHEN c.ai_paraphrase THEN 'outside_ai'
        WHEN NOT EXISTS (SELECT 1 FROM cycle_question q WHERE q.cycle_id = c.id) THEN 'questions'
        WHEN NOT EXISTS (SELECT 1 FROM participant p WHERE p.cycle_id = c.id AND p.approved) THEN 'participants'
        -- three seats, held by people who are in the directory now (person_key is written by the 0046 trigger, not the caller)
        WHEN (SELECT count(*) FROM cycle_holder h WHERE h.cycle_id = c.id) <> 3 THEN 'holder_count'
        WHEN EXISTS (SELECT 1 FROM cycle_holder h WHERE h.cycle_id = c.id
                        AND NOT EXISTS (SELECT 1 FROM directory d WHERE d.person_key = h.person_key)) THEN 'holder_directory'
        WHEN (SELECT count(DISTINCT h.person_key) FROM cycle_holder h WHERE h.cycle_id = c.id) <> 3
          OR (SELECT count(DISTINCT h.public_key) FROM cycle_holder h WHERE h.cycle_id = c.id) <> 3 THEN 'holder_distinct'
        WHEN EXISTS (SELECT 1 FROM cycle_holder h JOIN directory_grant g ON g.person_key = h.person_key OR lower(g.email) = h.email
                      WHERE h.cycle_id = c.id AND g.scope = 'surveys_admin') THEN 'holder_admin'
        WHEN EXISTS (SELECT 1 FROM cycle_holder h WHERE h.cycle_id = c.id
                        AND NOT EXISTS (SELECT 1 FROM directory_grant g
                                         WHERE g.person_key = h.person_key AND g.scope = 'surveys_key_holder')) THEN 'holder_scope'
        -- the seat is that holder's own active key. Its integrity code needs the master key, so only its presence is seen here
        WHEN EXISTS (SELECT 1 FROM cycle_holder h WHERE h.cycle_id = c.id
                        AND NOT EXISTS (SELECT 1 FROM holder_key k
                                         WHERE k.email = h.email AND k.fingerprint = h.fingerprint AND k.public_key = h.public_key
                                           AND k.fingerprint = encode(sha256(k.public_key), 'hex')
                                           AND k.verified_at IS NOT NULL AND k.mac IS NOT NULL
                                           AND k.revoked_at IS NULL AND k.superseded_at IS NULL)) THEN 'holder_key'
        WHEN (SELECT count(*) FROM wrapped_share s WHERE s.cycle_id = c.id AND octet_length(s.ciphertext) > 0) <> 3 THEN 'shares'
        WHEN (SELECT count(*) FROM cycle_role_key k WHERE k.cycle_id = c.id AND k.role IN ('self', 'manager', 'peer', 'report')
                 AND octet_length(k.sign_private_key_enc) > 0) <> 4 THEN 'role_keys'
        WHEN NOT EXISTS (SELECT 1 FROM cycle_key k WHERE k.cycle_id = c.id) THEN 'answer_key'
    END;
    IF bad IS NOT NULL THEN
        RAISE EXCEPTION 'a real cycle cannot launch in this state: %', bad USING ERRCODE = 'SV301', DETAIL = bad;
    END IF;
    RETURN NULL;
END $$;
REVOKE ALL ON FUNCTION real_run_launch_check() FROM PUBLIC;
CREATE CONSTRAINT TRIGGER real_run_launch_check AFTER UPDATE ON cycle
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW
    WHEN (NEW.real_run AND OLD.status = 'draft' AND NEW.status <> 'draft') EXECUTE FUNCTION real_run_launch_check();
-- surveys_web may INSERT a cycle with any status, so a row born launched is checked too.
CREATE CONSTRAINT TRIGGER real_run_launch_check_insert AFTER INSERT ON cycle
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW
    WHEN (NEW.real_run AND NEW.status <> 'draft') EXECUTE FUNCTION real_run_launch_check();

-- 3. «Код оголошено»: a seated holder states that the cycle code was posted to all staff. One row per cycle, never changed.
-- The launch mail of a real cycle waits for it and counts its window from announced_at (set by the database, not the caller).
CREATE TABLE cycle_code_announced (
    cycle_id     uuid PRIMARY KEY REFERENCES cycle (id),
    idx          smallint NOT NULL,
    holder_email text NOT NULL CHECK (holder_email = lower(holder_email)),
    announced_at timestamptz NOT NULL DEFAULT now(),
    FOREIGN KEY (cycle_id, idx) REFERENCES cycle_holder (cycle_id, idx)
);
CREATE FUNCTION cycle_code_announced_guard() RETURNS trigger LANGUAGE plpgsql
    SET search_path = pg_catalog, public, pg_temp AS $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM cycle_holder h JOIN cycle c ON c.id = h.cycle_id
                     JOIN directory d ON d.person_key = h.person_key
                    WHERE h.cycle_id = NEW.cycle_id AND h.idx = NEW.idx AND lower(d.work_email) = NEW.holder_email
                      AND c.status = 'launched' AND c.kind = '360') THEN
        RAISE EXCEPTION 'only a seated holder of a launched cycle announces its code';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER cycle_code_announced_guard BEFORE INSERT ON cycle_code_announced
    FOR EACH ROW EXECUTE FUNCTION cycle_code_announced_guard();
GRANT SELECT, INSERT (cycle_id, idx, holder_email) ON cycle_code_announced TO surveys_web;

-- 4. What the jobs read: the flag, and for the mail sender when (not by whom) the code was announced.
GRANT SELECT (real_run) ON cycle TO surveys_aggregate, surveys_notify;
GRANT SELECT (cycle_id, announced_at) ON cycle_code_announced TO surveys_notify;

-- 5. unopenable_cycles: the 0057 definition with ONE change in the `g` subquery: a holder is gone when the seated PERSON is not
-- in the directory (the seat's person_key, the same match unlock_share_guard uses), so a renamed address no longer counts as
-- a leaver. The test_keys exemption and the leak branch are untouched. CREATE OR REPLACE keeps the grants.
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
                             AND NOT EXISTS (SELECT 1 FROM directory d WHERE d.person_key = h.person_key)) g
     WHERE c.status = 'closed' AND (l.n >= 2 OR g.n >= 2)
       AND NOT EXISTS (SELECT 1 FROM report r WHERE r.cycle_id = c.id)
       AND NOT EXISTS (SELECT 1 FROM published_counts p WHERE p.cycle_id = c.id AND p.destroyed > 0)
$$;

-- 6. The audit action of the announcement. Read from the live constraint and extended, like 0057.
DO $$
DECLARE
    def text;
    newdef text;
BEGIN
    SELECT pg_get_constraintdef(oid) INTO def FROM pg_constraint
     WHERE conname = 'cycle_audit_action_check' AND conrelid = 'cycle_audit'::regclass;
    newdef := regexp_replace(def, '\]\)\)\)\s*$', ', ''announce_code''::text])))');
    IF def IS NULL OR newdef = def THEN
        RAISE EXCEPTION 'cycle_audit_action_check has an unexpected shape: %', def;
    END IF;
    ALTER TABLE cycle_audit DROP CONSTRAINT cycle_audit_action_check;
    EXECUTE 'ALTER TABLE cycle_audit ADD CONSTRAINT cycle_audit_action_check ' || newdef;
END $$;
