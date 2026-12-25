-- Migration 0190 (one flag for the rules of cycles launched from now on). No BEGIN/COMMIT (the applier wraps the file).
--
-- `owner_rules` = launched after this migration. Whatever behaves differently in such a cycle asks this flag; false = the
-- cycle keeps the access, letters, formula, deadline and check step it was launched with. A draft made before gets the new
-- rules when it is launched. Pulse waves never have it.
ALTER TABLE cycle ADD COLUMN owner_rules boolean NOT NULL DEFAULT false,
    -- chosen in the draft; they mean something only together with `owner_rules`
    ADD COLUMN forms_together boolean NOT NULL DEFAULT true,   -- no form about a person before their list is approved
    ADD COLUMN low_letter     boolean NOT NULL DEFAULT true,   -- the letter to managers when few forms are filled in
    ADD COLUMN extended_from  timestamptz,                     -- the deadline before its last extension
    ADD COLUMN access_confirmed_by text,                       -- who approved the choice of HR people who see scores
    ADD COLUMN access_confirmed_at timestamptz,
    ADD CONSTRAINT cycle_access_confirmed_by_somebody CHECK ((access_confirmed_by IS NULL) = (access_confirmed_at IS NULL));
-- view_as.cycle is `SELECT *`, expanded when the view was made: repeat it after adding a column (see 0061).
CREATE OR REPLACE VIEW view_as.cycle AS SELECT * FROM public.cycle;
GRANT SELECT (owner_rules) ON cycle TO surveys_aggregate, surveys_notify;

-- The name sorts before every other BEFORE trigger of `cycle` (they fire in name order), so the others already find the flag
-- in NEW at the launch. Not a definer function: `current_user` has to be the role that writes.
CREATE FUNCTION cycle_a_owner_rules() RETURNS trigger LANGUAGE plpgsql
    SET search_path = pg_catalog, public, pg_temp AS $$
BEGIN
    IF TG_OP = 'INSERT' THEN
        IF NEW.status = 'draft' THEN
            NEW.owner_rules := false;
            NEW.extended_from := NULL;
        END IF;
        RETURN NEW;
    END IF;
    IF OLD.status = 'draft' THEN
        NEW.owner_rules := NEW.status = 'launched' AND NEW.kind = '360';
        NEW.extended_from := NULL;
        RETURN NEW;
    END IF;
    IF (NEW.owner_rules, NEW.forms_together, NEW.low_letter, NEW.access_confirmed_by, NEW.access_confirmed_at)
       IS DISTINCT FROM
       (OLD.owner_rules, OLD.forms_together, OLD.low_letter, OLD.access_confirmed_by, OLD.access_confirmed_at) THEN
        RAISE EXCEPTION 'the rules of a cycle are fixed at launch';
    END IF;
    IF NEW.extended_from IS DISTINCT FROM OLD.extended_from AND (current_user = 'surveys_web' OR OLD.status <> 'launched') THEN
        RAISE EXCEPTION 'an extension is written only by the functions that move the deadline';
    END IF;
    RETURN NEW;
END $$;
REVOKE ALL ON FUNCTION cycle_a_owner_rules() FROM PUBLIC;
CREATE TRIGGER cycle_a_owner_rules BEFORE INSERT OR UPDATE ON cycle FOR EACH ROW EXECUTE FUNCTION cycle_a_owner_rules();

-- The people of HR whose reports are protected in a cycle. No role can write it yet. The rows have to live as long as the
-- reports of the cycle: without them a report would lose its protection.
CREATE TABLE cycle_protected_person (
    cycle_id   uuid NOT NULL REFERENCES cycle (id) ON DELETE CASCADE,
    person_key text NOT NULL,
    PRIMARY KEY (cycle_id, person_key)
);
GRANT SELECT ON cycle_protected_person TO surveys_web;

-- `p_person` = `report.reviewee_person` (a person key, not an address). Always false in a cycle launched before. A report
-- that leads to nobody of the cycle (NULL) counts as protected: nobody can say that it is not about a person of HR.
CREATE FUNCTION report_is_protected(p_cycle uuid, p_person text) RETURNS boolean LANGUAGE sql STABLE SECURITY DEFINER
    SET search_path = pg_catalog, public, pg_temp AS $$
    SELECT EXISTS (SELECT 1 FROM cycle c WHERE c.id = p_cycle AND c.owner_rules
                      AND (p_person IS NULL OR EXISTS (SELECT 1 FROM cycle_protected_person x
                                                        WHERE x.cycle_id = c.id AND x.person_key = p_person)))
$$;
REVOKE ALL ON FUNCTION report_is_protected(uuid, text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION report_is_protected(uuid, text) TO surveys_web;
