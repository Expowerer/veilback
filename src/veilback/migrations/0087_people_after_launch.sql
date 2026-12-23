-- Migration 0087. No BEGIN/COMMIT (the applier wraps the file).
--
-- 1. People added to a launched 360 cycle. 0085 freezes the reviewer list because a reviewer added later could open a
--    group that was to stay hidden. That stays. The only door is add_reviewers_after_launch(), and it keeps the reason:
--    a) a person with no reviewee rows gets a whole new set (self, manager, reports, peers); no earlier group exists;
--    b) a reviewee who is already there gets ONE more reviewer, and that group's threshold rises by one with it (k + r,
--       like a re-issue). A group is then shown only if the reviewers of the launch alone were enough to show it: each
--       added one raises the need by 1 and can add at most 1 answer. A manager is added only where there is none: a lone
--       manager is a labelled single answer, so no group of other people changes.
-- 2. Reminders go only to people with an open form, so the sender may read participant.done (see 0035).

-- How many reviewers were added after launch, per reviewee x role. Counts only: no reviewer. Only the function writes it.
CREATE TABLE late_reviewer_count (
    cycle_id uuid NOT NULL REFERENCES cycle (id),
    reviewee text NOT NULL,
    role     text NOT NULL CHECK (role IN ('peer', 'report')),
    n        integer NOT NULL CHECK (n > 0),
    PRIMARY KEY (cycle_id, reviewee, role)
);

-- Who was under review, as PERSONS, so a changed address cannot make somebody "new" a second time.
CREATE TABLE cycle_reviewee_person (
    cycle_id   uuid NOT NULL REFERENCES cycle (id),
    person_key text NOT NULL,
    PRIMARY KEY (cycle_id, person_key)
);

-- The pass for participant_list_frozen: a row written and removed by the function inside its own transaction. No role
-- has any privilege on it, so nobody else can make the trigger let a row in.
CREATE TABLE participant_late_ticket (
    txid     xid8 NOT NULL,
    cycle_id uuid NOT NULL,
    reviewee text NOT NULL,
    reviewer text NOT NULL,
    role     text NOT NULL,
    PRIMARY KEY (txid, cycle_id, reviewee, reviewer, role)
);

-- The invitation mail of the added people; the sender turns it into outbox rows.
CREATE TABLE notify_added (
    id           bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    cycle_id     uuid NOT NULL REFERENCES cycle (id),
    recipient    text NOT NULL,
    created_at   timestamptz NOT NULL DEFAULT now(),
    processed_at timestamptz
);
GRANT SELECT, DELETE, UPDATE (processed_at) ON notify_added TO surveys_notify;

-- Reminders skip people who have nothing left to fill in (replaces the 0035 rule that the sender never reads this).
GRANT SELECT (done) ON participant TO surveys_notify;
-- «Система» leaves reminders out of its mail queue counts: their number is the number of unfinished people.
GRANT SELECT (kind) ON notify_outbox TO surveys_web;

-- Retention, class `participation`.
GRANT SELECT (cycle_id), DELETE ON late_reviewer_count, cycle_reviewee_person, notify_added TO surveys_retention;

CREATE FUNCTION cycle_reviewee_person_freeze() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER
    SET search_path = pg_catalog, public, pg_temp AS $$
BEGIN
    INSERT INTO cycle_reviewee_person (cycle_id, person_key)
    SELECT DISTINCT p.cycle_id, d.person_key FROM participant p JOIN directory d ON lower(d.work_email) = lower(p.reviewee)
     WHERE p.cycle_id = NEW.id AND d.person_key IS NOT NULL
    ON CONFLICT DO NOTHING;
    RETURN NEW;
END $$;
REVOKE ALL ON FUNCTION cycle_reviewee_person_freeze() FROM PUBLIC;
CREATE TRIGGER cycle_reviewee_person_freeze AFTER UPDATE OF status ON cycle
    FOR EACH ROW WHEN (OLD.status = 'draft' AND NEW.status <> 'draft') EXECUTE FUNCTION cycle_reviewee_person_freeze();

-- Cycles launched before this migration (as the directory reads today).
INSERT INTO cycle_reviewee_person (cycle_id, person_key)
SELECT DISTINCT p.cycle_id, d.person_key FROM participant p JOIN cycle c ON c.id = p.cycle_id
  JOIN directory d ON lower(d.work_email) = lower(p.reviewee)
 WHERE c.status <> 'draft' AND d.person_key IS NOT NULL;

-- The 0085 definition plus the ticket: an INSERT of an approved row (or a switched-off self row) that the function
-- announced in this transaction.
CREATE OR REPLACE FUNCTION participant_list_frozen() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER
    SET search_path = pg_catalog, public, pg_temp AS $$
DECLARE
    from_cycle uuid := NEW.cycle_id;
    st text;
BEGIN
    IF TG_OP = 'INSERT' AND (NEW.approved OR NEW.role = 'self') AND EXISTS (
            SELECT 1 FROM participant_late_ticket t WHERE t.txid = pg_current_xact_id()
               AND (t.cycle_id, t.reviewee, t.reviewer, t.role) = (NEW.cycle_id, NEW.reviewee, NEW.reviewer, NEW.role)) THEN
        RETURN NEW;
    END IF;
    IF TG_OP = 'UPDATE' THEN
        IF (NEW.cycle_id, NEW.reviewee, NEW.reviewer, NEW.role, NEW.approved)
           IS NOT DISTINCT FROM (OLD.cycle_id, OLD.reviewee, OLD.reviewer, OLD.role, OLD.approved) THEN
            RETURN NEW;
        END IF;
        from_cycle := OLD.cycle_id;
    END IF;
    FOR st IN SELECT c.status FROM cycle c WHERE c.id IN (from_cycle, NEW.cycle_id) ORDER BY c.id FOR SHARE LOOP
        IF st <> 'draft' THEN
            RAISE EXCEPTION 'the list of reviewers is fixed at launch';
        END IF;
    END LOOP;
    RETURN NEW;
END $$;

-- Refusals: SQLSTATE SV401, the reason as a fixed code in DETAIL (nobody is named).
--   status    not a launched 360 cycle, or a cancel is pending
--   deadline  the closing time has passed
--   people    an address that is not in the directory, or belongs to an outside reviewer
--   shape     roles / list do not fit (self exactly once in a new set and it is the person; no self otherwise)
--   twice     one person twice, or already reviewing this reviewee
--   reviewee  "new" person who already is (or was) under review, or an existing one who is not
--   manager   a second manager
--   peers     more peers than allowed
-- Returns the number of rows added. `p_max_peers` is the web app's cap (a convenience limit, not part of anonymity).
CREATE FUNCTION add_reviewers_after_launch(p_cycle uuid, p_reviewee text, p_reviewers text[], p_roles text[],
                                           p_new boolean, p_actor text, p_max_peers integer)
    RETURNS integer LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp AS $$
DECLARE
    c cycle%ROWTYPE;
    total integer := coalesce(array_length(p_reviewers, 1), 0);
    who text := lower(trim(p_reviewee));
    stored_reviewee text;
    person text;
    i integer;
    reviewer_email text;
    r text;
    detail text;
    self_off boolean;
BEGIN
    SELECT * INTO c FROM cycle WHERE id = p_cycle FOR UPDATE;
    IF NOT FOUND OR c.kind <> '360' OR c.status <> 'launched'
       OR EXISTS (SELECT 1 FROM cycle_cancel_request q WHERE q.cycle_id = p_cycle) THEN
        RAISE EXCEPTION 'people are added to a launched 360 cycle only' USING ERRCODE = 'SV401', DETAIL = 'status';
    END IF;
    IF c.closes_at IS NOT NULL AND c.closes_at <= clock_timestamp() THEN
        RAISE EXCEPTION 'the deadline has passed' USING ERRCODE = 'SV401', DETAIL = 'deadline';
    END IF;
    IF total < 1 OR total <> coalesce(array_length(p_roles, 1), 0) OR p_new IS NULL
       OR (NOT p_new AND total <> 1) OR coalesce(trim(p_actor), '') = '' THEN
        RAISE EXCEPTION 'bad list' USING ERRCODE = 'SV401', DETAIL = 'shape';
    END IF;

    SELECT d.work_email, d.person_key INTO stored_reviewee, person FROM directory d WHERE lower(d.work_email) = who;
    IF p_new THEN
        IF stored_reviewee IS NULL THEN
            RAISE EXCEPTION 'not in the directory' USING ERRCODE = 'SV401', DETAIL = 'people';
        END IF;
        IF EXISTS (SELECT 1 FROM participant p WHERE p.cycle_id = p_cycle AND lower(p.reviewee) = who)
           OR EXISTS (SELECT 1 FROM cycle_reviewee_person s WHERE s.cycle_id = p_cycle AND s.person_key = person) THEN
            RAISE EXCEPTION 'already under review' USING ERRCODE = 'SV401', DETAIL = 'reviewee';
        END IF;
        IF (SELECT count(*) FROM unnest(p_roles) x WHERE x = 'self') <> 1 THEN
            RAISE EXCEPTION 'a new set has one self row' USING ERRCODE = 'SV401', DETAIL = 'shape';
        END IF;
        IF (SELECT count(*) FROM unnest(p_roles) x WHERE x = 'manager') > 1 THEN
            RAISE EXCEPTION 'one manager' USING ERRCODE = 'SV401', DETAIL = 'manager';
        END IF;
        IF (SELECT count(*) FROM unnest(p_roles) x WHERE x = 'peer') > p_max_peers THEN
            RAISE EXCEPTION 'too many peers' USING ERRCODE = 'SV401', DETAIL = 'peers';
        END IF;
    ELSE
        -- the spelling the rows of this reviewee already use: a second spelling would be a second report
        SELECT p.reviewee INTO stored_reviewee FROM participant p
         WHERE p.cycle_id = p_cycle AND lower(p.reviewee) = who AND p.role = 'self' LIMIT 1;
        IF stored_reviewee IS NULL THEN
            RAISE EXCEPTION 'not under review' USING ERRCODE = 'SV401', DETAIL = 'reviewee';
        END IF;
    END IF;

    -- one person once per reviewee, whatever the role (rule W4: one person in two groups could unmask them)
    IF (SELECT count(DISTINCT lower(trim(x))) FROM unnest(p_reviewers) x) <> total THEN
        RAISE EXCEPTION 'one person twice' USING ERRCODE = 'SV401', DETAIL = 'twice';
    END IF;

    -- A cycle made without self forms has its self rows not approved: a person added now gets no self form either.
    SELECT coalesce(NOT bool_or(p.approved), false) INTO self_off FROM participant p
     WHERE p.cycle_id = p_cycle AND p.role = 'self';

    FOR i IN 1..total LOOP
        r := p_roles[i];
        IF r IS NULL OR r NOT IN ('self', 'manager', 'peer', 'report') OR (r = 'self' AND NOT p_new)
           OR (r = 'self') <> (lower(trim(p_reviewers[i])) = who) THEN
            RAISE EXCEPTION 'bad role' USING ERRCODE = 'SV401', DETAIL = 'shape';
        END IF;
        SELECT d.work_email INTO reviewer_email FROM directory d WHERE lower(d.work_email) = lower(trim(p_reviewers[i]));
        IF NOT FOUND OR EXISTS (SELECT 1 FROM external_reviewer e
                                 WHERE e.cycle_id = p_cycle AND e.email = lower(reviewer_email)) THEN
            RAISE EXCEPTION 'not a directory person' USING ERRCODE = 'SV401', DETAIL = 'people';
        END IF;
        IF EXISTS (SELECT 1 FROM participant p WHERE p.cycle_id = p_cycle AND lower(p.reviewee) = who
                                                 AND lower(p.reviewer) = lower(reviewer_email)) THEN
            RAISE EXCEPTION 'already a reviewer of this person' USING ERRCODE = 'SV401', DETAIL = 'twice';
        END IF;
        IF NOT p_new THEN
            IF r = 'manager' THEN
                IF EXISTS (SELECT 1 FROM participant p WHERE p.cycle_id = p_cycle AND lower(p.reviewee) = who
                                                         AND p.role = 'manager') THEN
                    RAISE EXCEPTION 'one manager' USING ERRCODE = 'SV401', DETAIL = 'manager';
                END IF;
            ELSE
                IF r = 'peer' AND (SELECT count(*) FROM participant p WHERE p.cycle_id = p_cycle
                                      AND lower(p.reviewee) = who AND p.role = 'peer') >= p_max_peers THEN
                    RAISE EXCEPTION 'too many peers' USING ERRCODE = 'SV401', DETAIL = 'peers';
                END IF;
                -- the threshold rises in the same step as the row
                INSERT INTO late_reviewer_count (cycle_id, reviewee, role, n) VALUES (p_cycle, who, r, 1)
                ON CONFLICT (cycle_id, reviewee, role) DO UPDATE SET n = late_reviewer_count.n + 1;
            END IF;
        END IF;
        INSERT INTO participant_late_ticket (txid, cycle_id, reviewee, reviewer, role)
        VALUES (pg_current_xact_id(), p_cycle, stored_reviewee, reviewer_email, r);
        INSERT INTO participant (cycle_id, reviewee, reviewer, role, approved, nominated_by)
        VALUES (p_cycle, stored_reviewee, reviewer_email, r, NOT (r = 'self' AND self_off),
                CASE WHEN r = 'peer' THEN lower(p_actor) END);
        DELETE FROM participant_late_ticket WHERE txid = pg_current_xact_id() AND cycle_id = p_cycle;
        IF NOT (r = 'self' AND self_off) THEN  -- no form, no invitation
            INSERT INTO notify_added (cycle_id, recipient) VALUES (p_cycle, lower(reviewer_email));
        END IF;
    END LOOP;

    IF p_new AND person IS NOT NULL THEN
        INSERT INTO cycle_reviewee_person (cycle_id, person_key) VALUES (p_cycle, person) ON CONFLICT DO NOTHING;
    END IF;
    detail := CASE WHEN p_new
                   THEN 'додано після запуску нову людину: ' || who || ' (' || array_to_string(p_roles, ', ') || ')'
                   ELSE 'додано після запуску: ' || lower(trim(p_reviewers[1])) || ' → ' || who || ' (' || p_roles[1] || ')' END;
    INSERT INTO cycle_audit (cycle_id, action, actor, detail) VALUES (p_cycle, 'late_add', p_actor, left(detail, 200));
    RETURN total;
END $$;
REVOKE ALL ON FUNCTION add_reviewers_after_launch(uuid, text, text[], text[], boolean, text, integer) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION add_reviewers_after_launch(uuid, text, text[], text[], boolean, text, integer) TO surveys_web;

-- The aggregation job's only way to the numbers (it raises the group thresholds by them).
CREATE FUNCTION late_reviewer_counts(p_cycle uuid) RETURNS TABLE (reviewee text, role text, n integer)
    LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp AS $$
    SELECT l.reviewee, l.role, l.n FROM late_reviewer_count l WHERE l.cycle_id = p_cycle
$$;
REVOKE ALL ON FUNCTION late_reviewer_counts(uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION late_reviewer_counts(uuid) TO surveys_aggregate;

-- 'late_add' joins the cycle_audit actions. The list is read from the live constraint and extended.
DO $$
DECLARE
    def text;
    newdef text;
BEGIN
    SELECT pg_get_constraintdef(oid) INTO def FROM pg_constraint
     WHERE conname = 'cycle_audit_action_check' AND conrelid = 'cycle_audit'::regclass;
    newdef := regexp_replace(def, '\]\)\)\)\s*$', ', ''late_add''::text])))');
    IF def IS NULL OR newdef = def THEN
        RAISE EXCEPTION 'cycle_audit_action_check has an unexpected shape: %', def;
    END IF;
    ALTER TABLE cycle_audit DROP CONSTRAINT cycle_audit_action_check;
    EXECUTE 'ALTER TABLE cycle_audit ADD CONSTRAINT cycle_audit_action_check ' || newdef;
END $$;
