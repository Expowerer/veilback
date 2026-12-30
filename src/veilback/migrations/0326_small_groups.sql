-- Migration 0326 (rule switch `small_groups`). No BEGIN/COMMIT (the applier wraps the file).
--
-- With the switch on, the scores of colleagues and direct reports are shown from one answer. The participation list by
-- name (0206) then tells too much: «all sent» next to a shown figure of a group of three says who is behind it. Such a
-- cycle has no list, exactly as a cycle where the reader has no right to one.
UPDATE rule_switch SET built = true WHERE code = 'small_groups';

-- the letter of a cycle with the switch carries the warning
GRANT EXECUTE ON FUNCTION rule_on(uuid, text) TO surveys_notify;

ALTER FUNCTION participation_access(text, uuid) RENAME TO participation_access_before_small_groups;
REVOKE ALL ON FUNCTION participation_access_before_small_groups(text, uuid) FROM PUBLIC, surveys_web;

CREATE FUNCTION participation_access(p_actor text, p_cycle uuid) RETURNS text
    LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp AS $$
BEGIN
    IF rule_on(p_cycle, 'small_groups') THEN
        RETURN 'no';
    END IF;
    RETURN participation_access_before_small_groups(p_actor, p_cycle);
END $$;
REVOKE ALL ON FUNCTION participation_access(text, uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION participation_access(text, uuid) TO surveys_web;
