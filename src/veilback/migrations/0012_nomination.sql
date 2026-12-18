-- surveys database, migration 0012 (RULES N1-N7; screen `nominate`). No BEGIN/COMMIT (the applier wraps the file).
-- A nomination is a participant row (role 'peer', approved = false until the manager decides). Two additions:
--   1. who put the row there (the reviewee, or the manager who added it: the mock's "Додано керівником" chip);
--   2. the web role may delete a peer row (a manager removes a nomination), but only while the cycle is open and
--      before a ballot was issued for it, so a removal can never shrink the answer cap (0005) under issued ballots.

ALTER TABLE participant ADD COLUMN nominated_by text;

GRANT DELETE ON participant TO surveys_web;

CREATE FUNCTION participant_web_delete_guard() RETURNS trigger LANGUAGE plpgsql
    SET search_path = pg_catalog, public, pg_temp AS $$
BEGIN
    IF current_user = 'surveys_web' THEN
        IF OLD.role <> 'peer'
           OR (SELECT status FROM cycle WHERE id = OLD.cycle_id) NOT IN ('draft', 'launched') THEN
            RAISE EXCEPTION 'the web role removes only peer nominations of an open cycle (rule N6)';
        END IF;
        IF EXISTS (SELECT 1 FROM issuance i WHERE i.cycle_id = OLD.cycle_id AND i.reviewer = OLD.reviewer
                    AND i.reviewee = OLD.reviewee AND i.role = OLD.role) THEN
            RAISE EXCEPTION 'a ballot was already issued for this assignment (rule N6)';
        END IF;
    END IF;
    RETURN OLD;
END $$;
CREATE TRIGGER participant_web_delete_guard BEFORE DELETE ON participant
    FOR EACH ROW EXECUTE FUNCTION participant_web_delete_guard();
