-- Migration 0011 (RULES C4, C5). No BEGIN/COMMIT (the applier wraps the file).
--
-- 1. C4: a closed cycle that can never be reported moves to 'abandoned', which is final.
ALTER TABLE cycle DROP CONSTRAINT cycle_status_check;
ALTER TABLE cycle ADD CONSTRAINT cycle_status_check
    CHECK (status IN ('draft', 'launched', 'closed', 'released', 'abandoned'));

-- 2. The forward-only trigger of 0007, with the one extra move closed -> abandoned. Nothing leaves 'abandoned'
--    and nothing but 'closed' reaches it.
CREATE OR REPLACE FUNCTION cycle_status_forward_only() RETURNS trigger LANGUAGE plpgsql
    SET search_path = pg_catalog, public, pg_temp AS $$
DECLARE
    old_rank integer := array_position(ARRAY['draft', 'launched', 'closed', 'released'], OLD.status);
    new_rank integer := array_position(ARRAY['draft', 'launched', 'closed', 'released'], NEW.status);
BEGIN
    IF NEW.status IS DISTINCT FROM OLD.status
       AND NOT (new_rank IS NOT DISTINCT FROM old_rank + 1)
       AND NOT (OLD.status = 'closed' AND NEW.status = 'abandoned') THEN
        RAISE EXCEPTION 'cycle status moves only forward draft>launched>closed>released, or closed>abandoned, not % to % (rules C3, C4)',
            OLD.status, NEW.status;
    END IF;
    RETURN NEW;
END $$;

-- 3. C4: who confirmed an abandon. Rows are written only by abandon_cycle_finish() below.
CREATE TABLE cycle_audit (
    id       bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    cycle_id uuid NOT NULL REFERENCES cycle (id),
    action   text NOT NULL CHECK (action IN ('abandon')),
    actor    text NOT NULL,   -- the surveys_admin
    holder   text NOT NULL,   -- the one named key holder
    at       timestamptz NOT NULL DEFAULT now()
);
GRANT SELECT ON cycle_audit TO surveys_web;

-- The last step of an abandon: audit row + status closed -> abandoned. A narrow definer function, so the
-- aggregate role gets no UPDATE on cycle. It runs after the J5 deletes (destroy_cycle_spent_tokens needs
-- 'closed'), in the same transaction.
CREATE FUNCTION abandon_cycle_finish(p_cycle uuid, p_actor text, p_holder text) RETURNS void
    LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp AS $$
BEGIN
    UPDATE cycle SET status = 'abandoned' WHERE id = p_cycle AND status = 'closed';
    IF NOT FOUND THEN
        RAISE EXCEPTION 'only a closed cycle can be abandoned (rule C4)';
    END IF;
    INSERT INTO cycle_audit (cycle_id, action, actor, holder) VALUES (p_cycle, 'abandon', p_actor, p_holder);
END $$;
REVOKE ALL ON FUNCTION abandon_cycle_finish(uuid, text, text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION abandon_cycle_finish(uuid, text, text) TO surveys_aggregate;
