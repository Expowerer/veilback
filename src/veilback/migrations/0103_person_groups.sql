-- Migration 0103. No BEGIN/COMMIT (the applier wraps the file).
--
-- Own groups of people («Групи»), to add the same people to many cycles. A group is only a list to copy from: adding it
-- writes ordinary participant rows, so a later change of the group never changes a cycle. Groups give no rights.
-- Members are kept by person_key (0046), never by address. `name` is the display name when the member was saved, so
-- that a person who has left the directory can still be named to the administrator, until the retention purge removes
-- the membership (class `directory`, the same clock and period as the other data of people who left).
CREATE TABLE person_group (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    name text NOT NULL UNIQUE CHECK (length(name) BETWEEN 1 AND 200),
    created_by text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE person_group_member (
    group_id uuid NOT NULL REFERENCES person_group (id) ON DELETE CASCADE,
    person_key text NOT NULL,
    name text NOT NULL,
    PRIMARY KEY (group_id, person_key)
);
GRANT SELECT, INSERT, DELETE ON person_group TO surveys_web;
GRANT UPDATE (name) ON person_group TO surveys_web;
GRANT SELECT, INSERT, DELETE ON person_group_member TO surveys_web;

CREATE TABLE person_group_gone (
    person_key text PRIMARY KEY,
    first_missing_at timestamptz NOT NULL
);
GRANT SELECT (person_key), DELETE ON person_group_member TO surveys_retention;
GRANT SELECT, INSERT, DELETE ON person_group_gone TO surveys_retention;

-- Creating, changing and deleting a group belongs to no cycle: its own audit action `person_group`, allowed without a
-- cycle like view-as (0038). The list is read from the live constraint and extended.
DO $$
DECLARE
    def text;
    newdef text;
BEGIN
    SELECT pg_get_constraintdef(oid) INTO def FROM pg_constraint
     WHERE conname = 'cycle_audit_action_check' AND conrelid = 'cycle_audit'::regclass;
    newdef := regexp_replace(def, '\]\)\)\)\s*$', ', ''person_group''::text])))');
    IF def IS NULL OR newdef = def THEN
        RAISE EXCEPTION 'cycle_audit_action_check has an unexpected shape: %', def;
    END IF;
    ALTER TABLE cycle_audit DROP CONSTRAINT cycle_audit_action_check;
    EXECUTE 'ALTER TABLE cycle_audit ADD CONSTRAINT cycle_audit_action_check ' || newdef;
END $$;

ALTER TABLE cycle_audit DROP CONSTRAINT cycle_audit_cycle_or_view_as;
ALTER TABLE cycle_audit ADD CONSTRAINT cycle_audit_cycle_or_view_as
    CHECK (cycle_id IS NOT NULL OR action IN ('view_as_start', 'view_as_stop', 'person_group'));
