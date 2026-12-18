-- surveys database, migration 0008 (RULES C1-C3; screen `cycle-setup`).
-- The form questions get their text and the optional comment; the web role may delete rows (a draft's
-- question list is replaced as a whole); question rows change only while the cycle is a draft.
-- No BEGIN/COMMIT (the applier wraps the file in one transaction).

ALTER TABLE cycle_question ADD COLUMN text text NOT NULL DEFAULT '';
-- the default keeps older seeds (position + id only) valid; the web repo never writes a blank text
ALTER TABLE cycle_question ADD CONSTRAINT cycle_question_text_len CHECK (length(text) <= 500);
-- The scale is always 1-5 (C2); only the optional comment is a per-question choice.
ALTER TABLE cycle_question ADD COLUMN has_comment boolean NOT NULL DEFAULT false;

GRANT DELETE ON cycle_question TO surveys_web;

CREATE FUNCTION cycle_question_draft_only() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
    cid uuid := CASE WHEN TG_OP = 'DELETE' THEN OLD.cycle_id ELSE NEW.cycle_id END;
BEGIN
    -- guards the web role (the only writer of questions); migrations and the jobs' own seeds are not the target
    IF current_user = 'surveys_web' AND (SELECT status FROM cycle WHERE id = cid) IS DISTINCT FROM 'draft' THEN
        RAISE EXCEPTION 'the questions of a cycle change only while it is a draft (rule C1)';
    END IF;
    RETURN CASE WHEN TG_OP = 'DELETE' THEN OLD ELSE NEW END;
END $$;
CREATE TRIGGER cycle_question_draft_only BEFORE INSERT OR UPDATE OR DELETE ON cycle_question
    FOR EACH ROW EXECUTE FUNCTION cycle_question_draft_only();
