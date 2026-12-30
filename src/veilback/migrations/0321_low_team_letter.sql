-- Migration 0321 (the letter about few forms is judged for each manager's own team, not for the whole cycle). No
-- BEGIN/COMMIT (the applier wraps the file).
--
-- Team = the direct reports: who the cycle names a manager for, else the directory. Counted are the forms GIVEN TO them to
-- fill in; declined, not yet given out, cancelled (their rows are gone), marked done by HR and forms that cannot count
-- are left out. Read is only «this form was sent» (`participant.done`), which nothing links to an answer. The count is
-- made at the two moments of 0203 and stored as a list of managers: no figure, and nothing changes between the counts.

-- The smallest team that gets the letter. With one or two people the letter itself says who has not sent; with three or
-- four, one colleague saying «I have sent mine» settles that all the others have not. From five it does not.
CREATE FUNCTION low_team_min() RETURNS integer LANGUAGE sql IMMUTABLE SET search_path = pg_catalog AS $$ SELECT 5 $$;
REVOKE ALL ON FUNCTION low_team_min() FROM PUBLIC;

-- The last count of a cycle; only the mail job reads it, through the function below.
CREATE TABLE fill_low_team (
    cycle_id uuid NOT NULL REFERENCES cycle (id) ON DELETE CASCADE,
    day      date NOT NULL,
    manager  text NOT NULL,
    PRIMARY KEY (cycle_id, day, manager)
);

-- 40 % or less of the team's forms are sent. Nobody may hold more than 40 % of them: whoever does would be named by the
-- letter as not finished.
CREATE FUNCTION low_teams(p_cycle uuid) RETURNS TABLE (manager text) LANGUAGE sql STABLE
    SET search_path = pg_catalog, public, pg_temp AS $$
    WITH named AS (
        SELECT lower(p.reviewee) AS member, lower(p.reviewer) AS manager FROM participant p
         WHERE p.cycle_id = p_cycle AND p.role IN ('manager', 'manager2')),
    team AS (
        SELECT member, manager FROM named
         UNION
        SELECT lower(d.work_email), lower(d.manager_email) FROM directory d
         WHERE d.manager_email IS NOT NULL AND NOT EXISTS (SELECT 1 FROM named x WHERE x.member = lower(d.work_email))),
    forms AS (
        SELECT lower(p.reviewer) AS member, count(*) AS n, count(*) FILTER (WHERE p.done) AS sent
          FROM participant p
         WHERE p.cycle_id = p_cycle AND p.approved AND NOT p.declined AND NOT form_cannot_count(p.cycle_id, p.reviewer)
           AND NOT EXISTS (SELECT 1 FROM hr_marked_done h WHERE (h.cycle_id, h.reviewee, h.reviewer, h.role)
                                                              = (p.cycle_id, p.reviewee, p.reviewer, p.role))
         GROUP BY lower(p.reviewer))
    SELECT t.manager FROM team t JOIN forms f USING (member)
     WHERE t.manager <> t.member
     GROUP BY t.manager
    HAVING count(*) >= low_team_min() AND 5 * sum(f.sent) <= 2 * sum(f.n) AND 5 * max(f.n) <= 2 * sum(f.n)
$$;
REVOKE ALL ON FUNCTION low_teams(uuid) FROM PUBLIC;

CREATE FUNCTION fill_low_team_count() RETURNS trigger LANGUAGE plpgsql SET search_path = pg_catalog, public, pg_temp AS $$
BEGIN
    DELETE FROM fill_low_team WHERE cycle_id = NEW.cycle_id AND (NEW.moment = 'final' OR day <> NEW.day);
    IF NEW.moment <> 'final' THEN
        INSERT INTO fill_low_team (cycle_id, day, manager)
        SELECT NEW.cycle_id, NEW.day, t.manager FROM low_teams(NEW.cycle_id) t ON CONFLICT DO NOTHING;
    END IF;
    RETURN NULL;
END $$;
REVOKE ALL ON FUNCTION fill_low_team_count() FROM PUBLIC;
CREATE TRIGGER fill_low_team_count AFTER UPDATE OF range ON fill_moment FOR EACH ROW
    WHEN (OLD.range IS NULL AND NEW.range IS NOT NULL) EXECUTE FUNCTION fill_low_team_count();

-- Who gets the letter on this day.
DROP FUNCTION low_participation_managers(uuid);
CREATE FUNCTION low_participation_managers(p_cycle uuid, p_day date) RETURNS TABLE (email text) LANGUAGE sql STABLE
    SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp AS $$
    SELECT t.manager FROM fill_low_team t
     WHERE t.cycle_id = p_cycle AND t.day = p_day
       AND EXISTS (SELECT 1 FROM directory d WHERE lower(d.work_email) = t.manager)
$$;
REVOKE ALL ON FUNCTION low_participation_managers(uuid, date) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION low_participation_managers(uuid, date) TO surveys_notify;
