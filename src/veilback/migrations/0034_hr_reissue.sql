-- Migration 0034 (RULES L4, L5, D1, A1, J6). No BEGIN/COMMIT (the applier wraps the file).
--
-- HR re-issue of a lost ballot (L5) and HR "mark done" (L4).
--
-- 1. ballot_reissue: one row per cycle x reviewer x reviewee x role that got its single L5 re-issue (the primary key
--    IS the "once" rule). Its row count per assignment is the ballot generation the answer form exposes as `gen`
--    (0 = first ballot, 1 = re-issued) and, grouped by reviewee x role, the `r` of A1 (k + r) and J6. No timestamp
--    (like G5); when and by whom sits in cycle_audit.
CREATE TABLE ballot_reissue (
    cycle_id uuid NOT NULL,
    reviewer text NOT NULL,
    reviewee text NOT NULL,
    role     text NOT NULL,
    PRIMARY KEY (cycle_id, reviewer, reviewee, role),
    FOREIGN KEY (cycle_id, reviewee, reviewer, role) REFERENCES participant (cycle_id, reviewee, reviewer, role)
);
-- Read only for the web role; rows are written solely by reissue_ballot() below.
GRANT SELECT ON ballot_reissue TO surveys_web;

-- 2. Two new audit actions. The list is read from the live constraint and extended, so it keeps whatever the
--    earlier migrations (0028, 0030, ...) put in it.
DO $$
DECLARE
    def text;
    newdef text;
BEGIN
    SELECT pg_get_constraintdef(oid) INTO def FROM pg_constraint
     WHERE conname = 'cycle_audit_action_check' AND conrelid = 'cycle_audit'::regclass;
    newdef := regexp_replace(def, '\]\)\)\)\s*$', ', ''ballot_reissue''::text, ''mark_done''::text])))');
    IF def IS NULL OR newdef = def THEN
        RAISE EXCEPTION 'cycle_audit_action_check has an unexpected shape: %', def;
    END IF;
    ALTER TABLE cycle_audit DROP CONSTRAINT cycle_audit_action_check;
    EXECUTE 'ALTER TABLE cycle_audit ADD CONSTRAINT cycle_audit_action_check ' || newdef;
END $$;

-- 3. L5: the whole re-issue in one transaction, for surveys_web only. The checks and the writes are one step under a
--    row lock on the participant row, so two HR clicks can never re-issue twice:
--      SV101 no such approved participant row in a launched cycle
--      SV102 the row is already done (G5)
--      SV103 this row was already re-issued (once per cycle x reviewer x reviewee x role)
--      SV104 no ballot was issued to this person yet (nothing to replace)
--    The old issuance row is deleted, so D1 lets the person's next request, with a NEW blinded message, claim a new
--    ballot (B8/D1 stay as they are for that request). A re-issue is audited with who (actor) and for whom; `at` is
--    the audit row's own time. Returns the new generation (1).
CREATE FUNCTION reissue_ballot(p_cycle uuid, p_reviewer text, p_reviewee text, p_role text, p_actor text)
    RETURNS integer LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp AS $$
DECLARE
    prow participant%ROWTYPE;
BEGIN
    SELECT p.* INTO prow FROM participant p JOIN cycle c ON c.id = p.cycle_id
     WHERE p.cycle_id = p_cycle AND lower(p.reviewer) = lower(p_reviewer)
       AND lower(p.reviewee) = lower(p_reviewee) AND p.role = p_role
       AND p.approved AND c.status = 'launched'
       FOR UPDATE OF p;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'no such participant row in a launched cycle (rule L5)' USING ERRCODE = 'SV101';
    END IF;
    IF prow.done THEN
        RAISE EXCEPTION 'the row is already done (rule L5)' USING ERRCODE = 'SV102';
    END IF;
    IF EXISTS (SELECT 1 FROM ballot_reissue b WHERE (b.cycle_id, b.reviewer, b.reviewee, b.role)
                                                  = (prow.cycle_id, prow.reviewer, prow.reviewee, prow.role)) THEN
        RAISE EXCEPTION 'already re-issued once (rule L5)' USING ERRCODE = 'SV103';
    END IF;
    DELETE FROM issuance i WHERE (i.cycle_id, i.reviewer, i.reviewee, i.role)
                               = (prow.cycle_id, prow.reviewer, prow.reviewee, prow.role);
    IF NOT FOUND THEN
        RAISE EXCEPTION 'no ballot was issued to this person yet (rule L5)' USING ERRCODE = 'SV104';
    END IF;
    INSERT INTO ballot_reissue (cycle_id, reviewer, reviewee, role)
    VALUES (prow.cycle_id, prow.reviewer, prow.reviewee, prow.role);
    INSERT INTO cycle_audit (cycle_id, action, actor, detail)
    VALUES (p_cycle, 'ballot_reissue', p_actor,
            left('повторна видача: ' || prow.reviewer || ' → ' || prow.reviewee || ' (' || prow.role || ')', 200));
    RETURN 1;
END $$;
REVOKE ALL ON FUNCTION reissue_ballot(uuid, text, text, text, text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION reissue_ballot(uuid, text, text, text, text) TO surveys_web;

-- 4. r for A1 (k + r) and J6: re-issues per reviewee x role of a cycle, counts only (no reviewer). The aggregate
--    role has no privilege on ballot_reissue or issuance, so this is its only way to read r.
CREATE FUNCTION reissue_counts(p_cycle uuid) RETURNS TABLE (reviewee text, role text, r integer)
    LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp AS $$
    SELECT lower(b.reviewee), b.role, count(*)::integer
      FROM ballot_reissue b WHERE b.cycle_id = p_cycle GROUP BY lower(b.reviewee), b.role
$$;
REVOKE ALL ON FUNCTION reissue_counts(uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION reissue_counts(uuid) TO surveys_aggregate;
