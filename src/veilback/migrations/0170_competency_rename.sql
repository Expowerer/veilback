-- Migration 0170 (renamed competencies: «old name -> new name», kept by HR). No BEGIN/COMMIT (the applier wraps the
-- file).
--
-- Only the comparison of two cycles reads this table: it changes no score, no form and no report. Rows are never
-- edited or deleted: a link is withdrawn (removed_*), and putting it back is a new row, so the table is its own
-- history. `*_key` = the name without case and extra spaces (core/competency_map.py).
CREATE TABLE competency_rename (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    old_name text NOT NULL CHECK (length(old_name) BETWEEN 1 AND 100),
    old_key text NOT NULL CHECK (old_key <> ''),
    new_name text NOT NULL CHECK (length(new_name) BETWEEN 1 AND 100),
    new_key text NOT NULL CHECK (new_key <> ''),
    created_by text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    removed_by text,
    removed_at timestamptz,
    CHECK (old_key <> new_key),
    CHECK ((removed_by IS NULL) = (removed_at IS NULL))
);
CREATE UNIQUE INDEX competency_rename_one_link ON competency_rename (old_key) WHERE removed_at IS NULL;
GRANT SELECT ON competency_rename TO surveys_web;
GRANT INSERT (old_name, old_key, new_name, new_key, created_by) ON competency_rename TO surveys_web;
GRANT UPDATE (removed_by, removed_at) ON competency_rename TO surveys_web;

-- No circles, also when two people add a link at the same moment: the writers queue, and each looks with a fresh
-- snapshot. A row only ever changes from «in force» to «withdrawn».
CREATE FUNCTION competency_rename_guard() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER
    SET search_path = pg_catalog, public, pg_temp AS $$
BEGIN
    IF TG_OP = 'UPDATE' THEN
        IF OLD.removed_at IS NOT NULL OR NEW.removed_at IS NULL
           OR (NEW.id, NEW.old_name, NEW.old_key, NEW.new_name, NEW.new_key, NEW.created_by, NEW.created_at)
              IS DISTINCT FROM
              (OLD.id, OLD.old_name, OLD.old_key, OLD.new_name, OLD.new_key, OLD.created_by, OLD.created_at) THEN
            RAISE EXCEPTION 'a competency link can only be withdrawn' USING ERRCODE = 'check_violation';
        END IF;
        RETURN NEW;
    END IF;
    PERFORM pg_advisory_xact_lock(hashtextextended('competency_rename', 0));
    IF EXISTS (WITH RECURSIVE chain(k) AS (
                   SELECT NEW.new_key
                   UNION
                   SELECT r.new_key FROM competency_rename r JOIN chain c ON r.old_key = c.k WHERE r.removed_at IS NULL)
               SELECT 1 FROM chain WHERE k = NEW.old_key) THEN
        RAISE EXCEPTION 'competency links would form a circle' USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END $$;
REVOKE ALL ON FUNCTION competency_rename_guard() FROM PUBLIC;
CREATE TRIGGER competency_rename_guard BEFORE INSERT OR UPDATE ON competency_rename
    FOR EACH ROW EXECUTE FUNCTION competency_rename_guard();

-- Adding and withdrawing a link belongs to no cycle: its own audit action, allowed without a cycle. Both lists are read
-- from the live constraints and extended, so an action another migration added stays.
DO $$
DECLARE
    con text;
    def text;
    newdef text;
BEGIN
    FOREACH con IN ARRAY ARRAY['cycle_audit_action_check', 'cycle_audit_cycle_or_view_as'] LOOP
        SELECT pg_get_constraintdef(oid) INTO def FROM pg_constraint
         WHERE conname = con AND conrelid = 'cycle_audit'::regclass;
        newdef := regexp_replace(def, '\](\)+)\s*$', ', ''competency_rename''::text]\1');
        IF def IS NULL OR newdef = def THEN
            RAISE EXCEPTION '% has an unexpected shape: %', con, def;
        END IF;
        EXECUTE format('ALTER TABLE cycle_audit DROP CONSTRAINT %I', con);
        EXECUTE format('ALTER TABLE cycle_audit ADD CONSTRAINT %I %s', con, newdef);
    END LOOP;
END $$;
