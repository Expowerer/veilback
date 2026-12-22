-- surveys database, migration 0075. No BEGIN/COMMIT (the applier wraps the file).
-- A question keeps its common text (peers read it) and may carry its own text for self, manager and direct report,
-- a short title and a hint. `scored = false` = an open question: a comment only, no 1-5 score, in no average.
-- The draft-only guard of cycle_question (0008/0060) covers the new columns, so they are frozen at launch like the
-- rest; the table-level grants of 0004 cover them too. Existing rows stay scored with no extra text.

ALTER TABLE cycle_question
    ADD COLUMN title text CONSTRAINT cycle_question_title_len CHECK (length(title) BETWEEN 1 AND 100),
    ADD COLUMN note text CONSTRAINT cycle_question_note_len CHECK (length(note) BETWEEN 1 AND 500),
    ADD COLUMN text_self text CONSTRAINT cycle_question_text_self_len CHECK (length(text_self) BETWEEN 1 AND 500),
    ADD COLUMN text_manager text CONSTRAINT cycle_question_text_manager_len CHECK (length(text_manager) BETWEEN 1 AND 500),
    ADD COLUMN text_report text CONSTRAINT cycle_question_text_report_len CHECK (length(text_report) BETWEEN 1 AND 500),
    ADD COLUMN scored boolean NOT NULL DEFAULT true,
    ADD CONSTRAINT cycle_question_open_has_comment CHECK (scored OR has_comment);

-- An open question is answered in words only, so its cycle needs free text. `free_text` is locked from launch on.
CREATE FUNCTION cycle_open_question_needs_free_text() RETURNS trigger LANGUAGE plpgsql
    SET search_path = pg_catalog, public, pg_temp AS $$
BEGIN
    IF NOT NEW.free_text AND EXISTS (SELECT 1 FROM cycle_question q WHERE q.cycle_id = NEW.id AND NOT q.scored) THEN
        RAISE EXCEPTION 'a cycle with an open question needs free text';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER cycle_open_question_needs_free_text BEFORE UPDATE ON cycle
    FOR EACH ROW WHEN (OLD.status = 'draft' AND NEW.status = 'launched')
    EXECUTE FUNCTION cycle_open_question_needs_free_text();
