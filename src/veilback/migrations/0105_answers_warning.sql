-- Migration 0105. No BEGIN/COMMIT (the applier wraps the file).
--
-- HR's warning during a launched 360 cycle: «some groups may not have enough answers». One state per cycle, no group,
-- no person, no count. Recomputed at most once a day, after 09:00 Kyiv, by the sender job (never by a page).
--   'small'  fewer than 5 anonymous groups that can reach their need: no warning is ever given for such a cycle
--   'short'  at least TWO of them have too few answers
--   'ok'     at most one has
-- Two, not one: with a threshold of one, «no warning» would say that everyone in every group of exactly three answered.

-- «Mark done» by HR sets participant.done without an answer; the check must not count it.
CREATE TABLE hr_marked_done (
    cycle_id uuid NOT NULL,
    reviewee text NOT NULL,
    reviewer text NOT NULL,
    role     text NOT NULL,
    PRIMARY KEY (cycle_id, reviewee, reviewer, role),
    FOREIGN KEY (cycle_id, reviewee, reviewer, role) REFERENCES participant (cycle_id, reviewee, reviewer, role)
        ON UPDATE CASCADE ON DELETE CASCADE
);
GRANT INSERT ON hr_marked_done TO surveys_web;

CREATE TABLE answers_warning (
    cycle_id uuid PRIMARY KEY REFERENCES cycle (id) ON DELETE CASCADE,
    day      date NOT NULL,  -- the 09:00 Kyiv slot it was computed for
    state    text NOT NULL CHECK (state IN ('small', 'short', 'ok'))
);
GRANT SELECT ON answers_warning TO surveys_web;

-- A group is anonymous: peers, direct reports, two or more managers. It needs 3 answers, plus one for every reviewer
-- added after launch (0087), outside reviewer (0080, peers) and re-issue (0034). Re-issues do not decide whether a group
-- counts at all: that would show whether a re-issue was refused.
CREATE FUNCTION refresh_answers_warnings() RETURNS void
    LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp AS $$
DECLARE
    slot date := ((clock_timestamp() AT TIME ZONE 'Europe/Kyiv') - interval '9 hours')::date;
    since timestamptz := (slot + time '09:00') AT TIME ZONE 'Europe/Kyiv';
BEGIN
    INSERT INTO answers_warning (cycle_id, day, state)
    SELECT c.id, slot,
           CASE WHEN count(*) FILTER (WHERE g.assigned >= g.floor) < 5 THEN 'small'
                WHEN count(*) FILTER (WHERE g.assigned >= g.floor AND g.done < g.floor + g.reissued) >= 2 THEN 'short'
                ELSE 'ok' END
      FROM cycle c
      LEFT JOIN LATERAL (
          SELECT a.assigned, a.done,
                 3 + coalesce((SELECT l.n FROM late_reviewer_count l
                                WHERE l.cycle_id = c.id AND l.reviewee = a.reviewee AND l.role = a.role), 0)
                   + coalesce((SELECT o.n FROM outside_reviewer_count o
                                WHERE o.cycle_id = c.id AND o.reviewee = a.reviewee AND a.role = 'peer'), 0) AS floor,
                 (SELECT count(*) FROM ballot_reissue b
                   WHERE b.cycle_id = c.id AND lower(b.reviewee) = a.reviewee AND b.role = a.role) AS reissued
            FROM (SELECT lower(p.reviewee) AS reviewee, p.role, count(*) AS assigned,
                         count(*) FILTER (WHERE p.done AND NOT EXISTS (
                             SELECT 1 FROM hr_marked_done h WHERE (h.cycle_id, h.reviewee, h.reviewer, h.role)
                                                                 = (p.cycle_id, p.reviewee, p.reviewer, p.role))) AS done
                    FROM participant p
                   WHERE p.cycle_id = c.id AND p.approved AND p.role IN ('manager', 'peer', 'report')
                   GROUP BY lower(p.reviewee), p.role
                  HAVING p.role <> 'manager' OR count(*) >= 2) a
      ) g ON true
     WHERE c.kind = '360' AND c.status = 'launched' AND c.launched_at < since  -- first one at the first 09:00 after launch
       AND NOT EXISTS (SELECT 1 FROM answers_warning w WHERE w.cycle_id = c.id AND w.day >= slot)
     GROUP BY c.id
    ON CONFLICT (cycle_id) DO UPDATE SET day = EXCLUDED.day, state = EXCLUDED.state;
END $$;
REVOKE ALL ON FUNCTION refresh_answers_warnings() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION refresh_answers_warnings() TO surveys_notify;
