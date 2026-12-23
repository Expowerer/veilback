-- surveys database, migration 0093. No BEGIN/COMMIT (the applier wraps the file).
-- A question may name its competency (the form and the report group by it) and may be required. Required is checked
-- in the reviewer's browser before encryption only: the server cannot read an answer. The draft-only guard of
-- cycle_question (0008/0060) covers the new columns and the table-level grants of 0004 cover them. Existing rows:
-- no competency, not required.

ALTER TABLE cycle_question
    ADD COLUMN competency text CONSTRAINT cycle_question_competency_len CHECK (length(competency) BETWEEN 1 AND 100),
    ADD COLUMN required boolean NOT NULL DEFAULT false;
