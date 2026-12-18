-- surveys database, migration 0015 (RULES C6-C10; cycle-setup step "3 · Учасники"). No BEGIN/COMMIT (the applier
-- wraps the file).
-- Changing a person's manager for one cycle replaces their `manager` row and the mirrored `report` row. 0012 lets the
-- web role delete only `peer` rows; the guard now also lets it delete `self`/`manager`/`report` rows, but ONLY while
-- the cycle is a draft (no ballot can exist then; a launched cycle keeps its list, C2).
CREATE OR REPLACE FUNCTION participant_web_delete_guard() RETURNS trigger LANGUAGE plpgsql
    SET search_path = pg_catalog, public, pg_temp AS $$
DECLARE
    st text := (SELECT status FROM cycle WHERE id = OLD.cycle_id);
BEGIN
    IF current_user = 'surveys_web' THEN
        IF NOT (st = 'draft' OR (OLD.role = 'peer' AND st = 'launched')) THEN
            RAISE EXCEPTION 'the web role removes a peer nomination of an open cycle, or any row of a draft (rules N6, C8)';
        END IF;
        IF EXISTS (SELECT 1 FROM issuance i WHERE i.cycle_id = OLD.cycle_id AND i.reviewer = OLD.reviewer
                    AND i.reviewee = OLD.reviewee AND i.role = OLD.role) THEN
            RAISE EXCEPTION 'a ballot was already issued for this assignment (rule N6)';
        END IF;
    END IF;
    RETURN OLD;
END $$;
