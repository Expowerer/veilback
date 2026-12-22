-- surveys database, migration 0065. No BEGIN/COMMIT (the applier wraps the file).
-- Which roles are asked a question. One question list per cycle, a role set per question; existing rows get all four.
-- The draft-only guard of cycle_question (0008/0060) covers the column, and both web and aggregate roles hold table-level
-- SELECT on the table (0004).

ALTER TABLE cycle_question ADD COLUMN roles text[] NOT NULL DEFAULT '{self,manager,peer,report}'
    CONSTRAINT cycle_question_roles_check
    CHECK (cardinality(roles) > 0 AND roles <@ ARRAY['self', 'manager', 'peer', 'report']);
