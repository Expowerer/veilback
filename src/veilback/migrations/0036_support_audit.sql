-- Migration 0036 (RULES L4, L5, G8). No BEGIN/COMMIT (the applier wraps the file).
--
-- Audit points F-a and F-d of the HR support screen.
-- 1. F-a: every support lookup is audited ('support_lookup', written by surveys_web, which already has INSERT on
--    cycle_audit). The list is read from the live constraint and extended, like 0034.
DO $$
DECLARE
    def text;
    newdef text;
BEGIN
    SELECT pg_get_constraintdef(oid) INTO def FROM pg_constraint
     WHERE conname = 'cycle_audit_action_check' AND conrelid = 'cycle_audit'::regclass;
    newdef := regexp_replace(def, '\]\)\)\)\s*$', ', ''support_lookup''::text])))');
    IF def IS NULL OR newdef = def THEN
        RAISE EXCEPTION 'cycle_audit_action_check has an unexpected shape: %', def;
    END IF;
    ALTER TABLE cycle_audit DROP CONSTRAINT cycle_audit_action_check;
    EXECUTE 'ALTER TABLE cycle_audit ADD CONSTRAINT cycle_audit_action_check ' || newdef;
END $$;

-- 2. F-d: the re-issue audit row names actor + role + "re-issue" only, no reviewer and no reviewee. With the re-issue
--    marker in plaintext the unlock operator could otherwise name who wrote an attempt-1 answer. Body = 0034's, only
--    the audit detail differs.
CREATE OR REPLACE FUNCTION reissue_ballot(p_cycle uuid, p_reviewer text, p_reviewee text, p_role text, p_actor text)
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
    VALUES (p_cycle, 'ballot_reissue', p_actor, left('повторна видача (' || prow.role || ')', 200));
    RETURN 1;
END $$;
REVOKE ALL ON FUNCTION reissue_ballot(uuid, text, text, text, text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION reissue_ballot(uuid, text, text, text, text) TO surveys_web;
