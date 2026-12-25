-- Migration 0180 (nothing that is shown while answers are collected tells whether one person has answered).
-- No BEGIN/COMMIT (the applier wraps the file).
--
-- The progress page counted the forms at the moment it was opened, over the list as it was then. Whoever could approve a
-- list of one name, or add one person, compared the page before and after and read whether that person had answered.
-- Now one of two wide ranges is stored once a day, for the page and for the admins' letter alike, and it is made only
-- from the forms given out at the launch to people who can answer: a form given out later never moves it.

-- 1. The forms that never count: given out after the launch; of outside reviewers (the admin may hold the mailbox) and
--    of people added by hand who cannot sign in yet (known not to answer). Written by the two triggers only; no role
--    reads it. The set of counted forms is fixed at the launch.
CREATE TABLE uncounted_form (
    cycle_id uuid NOT NULL,
    reviewee text NOT NULL,
    reviewer text NOT NULL,
    role     text NOT NULL,
    PRIMARY KEY (cycle_id, reviewee, reviewer, role),
    FOREIGN KEY (cycle_id, reviewee, reviewer, role) REFERENCES participant (cycle_id, reviewee, reviewer, role)
        ON UPDATE CASCADE ON DELETE CASCADE
);

CREATE FUNCTION form_cannot_count(p_cycle uuid, p_reviewer text) RETURNS boolean LANGUAGE sql STABLE
    SET search_path = pg_catalog, public, pg_temp AS $$
    SELECT EXISTS (SELECT 1 FROM external_reviewer x WHERE x.cycle_id = p_cycle AND x.email = lower(p_reviewer))
        OR EXISTS (SELECT 1 FROM directory d JOIN manual_person h ON h.person_key = d.person_key
                    WHERE lower(d.work_email) = lower(p_reviewer) AND h.joined_at IS NULL)
$$;
REVOKE ALL ON FUNCTION form_cannot_count(uuid, text) FROM PUBLIC;

CREATE FUNCTION cycle_uncounted_forms() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER
    SET search_path = pg_catalog, public, pg_temp AS $$
BEGIN
    INSERT INTO uncounted_form (cycle_id, reviewee, reviewer, role)
    SELECT p.cycle_id, p.reviewee, p.reviewer, p.role FROM participant p
     WHERE p.cycle_id = NEW.id AND p.approved AND form_cannot_count(p.cycle_id, p.reviewer)
    ON CONFLICT DO NOTHING;
    RETURN NULL;
END $$;
REVOKE ALL ON FUNCTION cycle_uncounted_forms() FROM PUBLIC;
CREATE TRIGGER cycle_uncounted_forms AFTER UPDATE OF status ON cycle
    FOR EACH ROW WHEN (OLD.status = 'draft' AND NEW.status = 'launched' AND NEW.kind = '360')
    EXECUTE FUNCTION cycle_uncounted_forms();

CREATE FUNCTION participant_late_uncounted() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER
    SET search_path = pg_catalog, public, pg_temp AS $$
BEGIN
    INSERT INTO uncounted_form (cycle_id, reviewee, reviewer, role)
    SELECT NEW.cycle_id, NEW.reviewee, NEW.reviewer, NEW.role FROM cycle c WHERE c.id = NEW.cycle_id AND c.status <> 'draft'
    ON CONFLICT DO NOTHING;
    RETURN NULL;
END $$;
REVOKE ALL ON FUNCTION participant_late_uncounted() FROM PUBLIC;
CREATE TRIGGER participant_late_uncounted_new AFTER INSERT ON participant
    FOR EACH ROW WHEN (NEW.approved) EXECUTE FUNCTION participant_late_uncounted();
CREATE TRIGGER participant_late_uncounted_approved AFTER UPDATE OF approved ON participant
    FOR EACH ROW WHEN (NEW.approved AND NOT OLD.approved) EXECUTE FUNCTION participant_late_uncounted();

-- Cycles that already started: what the records still say about later additions (0087, 0150).
INSERT INTO uncounted_form (cycle_id, reviewee, reviewer, role)
SELECT p.cycle_id, p.reviewee, p.reviewer, p.role FROM participant p JOIN cycle c ON c.id = p.cycle_id
 WHERE c.kind = '360' AND c.status <> 'draft' AND p.approved
   AND (form_cannot_count(p.cycle_id, p.reviewer)
        OR (p.role = 'peer' AND EXISTS (SELECT 1 FROM peer_list l WHERE l.cycle_id = p.cycle_id
                                           AND l.reviewee = lower(p.reviewee) AND l.approved_at > c.launched_at))
        OR EXISTS (SELECT 1 FROM cycle_audit a WHERE a.cycle_id = p.cycle_id AND a.action = 'late_add'
                      AND (starts_with(a.detail, 'додано після запуску нову людину: ' || lower(p.reviewee) || ' (')
                           OR starts_with(a.detail, 'додано після запуску: ' || lower(p.reviewer) || ' → '
                                                    || lower(p.reviewee) || ' ('))))
ON CONFLICT DO NOTHING;

-- 2. The counted forms of a cycle. A form HR marked as done is not a sent one: HR would move the range by it.
CREATE FUNCTION counted_forms(p_cycle uuid) RETURNS TABLE (reviewee text, reviewer text, role text, sent boolean)
    LANGUAGE sql STABLE SET search_path = pg_catalog, public, pg_temp AS $$
    SELECT lower(p.reviewee), lower(p.reviewer), p.role,
           p.done AND NOT EXISTS (SELECT 1 FROM hr_marked_done h WHERE (h.cycle_id, h.reviewee, h.reviewer, h.role)
                                                                     = (p.cycle_id, p.reviewee, p.reviewer, p.role))
      FROM participant p
     WHERE p.cycle_id = p_cycle AND p.approved
       AND NOT EXISTS (SELECT 1 FROM uncounted_form u WHERE (u.cycle_id, u.reviewee, u.reviewer, u.role)
                                                          = (p.cycle_id, p.reviewee, p.reviewer, p.role))
$$;
REVOKE ALL ON FUNCTION counted_forms(uuid) FROM PUBLIC;

-- 3. The stored range. 'few' = no range is ever given: fewer than 10 people, or one person holds more than a quarter of
--    the forms, so that the answers of one person could decide it. Both are fixed at the launch.
CREATE TABLE fill_range (
    cycle_id uuid PRIMARY KEY REFERENCES cycle (id) ON DELETE CASCADE,
    day      date NOT NULL,  -- the 09:00 Kyiv slot it was counted for
    range    text NOT NULL CHECK (range IN ('few', 'less', 'half')),
    final    boolean NOT NULL DEFAULT false  -- counted once more after the end of collection
);
GRANT SELECT ON fill_range TO surveys_web;

CREATE FUNCTION refresh_fill_ranges() RETURNS void LANGUAGE plpgsql SECURITY DEFINER
    SET search_path = pg_catalog, public, pg_temp AS $$
DECLARE
    slot date := ((clock_timestamp() AT TIME ZONE 'Europe/Kyiv') - interval '9 hours')::date;
    since timestamptz := (slot + time '09:00') AT TIME ZONE 'Europe/Kyiv';
BEGIN
    INSERT INTO fill_range (cycle_id, day, range, final)
    SELECT c.id, slot,
           CASE WHEN f.people < 10 OR 4 * f.most > f.total THEN 'few'
                WHEN 200 * f.sent >= 99 * f.total THEN 'half' ELSE 'less' END,
           c.status <> 'launched'
      FROM cycle c
      CROSS JOIN LATERAL (SELECT count(*) AS people, coalesce(max(x.n), 0) AS most, coalesce(sum(x.n), 0) AS total,
                                 coalesce(sum(x.sent), 0) AS sent
                            FROM (SELECT count(*) AS n, count(*) FILTER (WHERE y.sent) AS sent
                                    FROM counted_forms(c.id) y GROUP BY y.reviewer) x) f
      LEFT JOIN fill_range r ON r.cycle_id = c.id
     WHERE c.kind = '360'
       AND ((c.status = 'launched' AND c.launched_at < since AND (r.day IS NULL OR r.day < slot))
            OR (c.status IN ('closed', 'released') AND NOT coalesce(r.final, false)))
    ON CONFLICT (cycle_id) DO UPDATE SET day = EXCLUDED.day, range = EXCLUDED.range, final = EXCLUDED.final;
END $$;
REVOKE ALL ON FUNCTION refresh_fill_ranges() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION refresh_fill_ranges() TO surveys_notify;

-- The admins' letter (0140) says what the page says, never something fresher. 'none' = not counted yet.
CREATE OR REPLACE FUNCTION reminder_fill_range(p_cycle uuid) RETURNS text LANGUAGE sql STABLE SECURITY DEFINER
    SET search_path = pg_catalog, public, pg_temp AS $$
    SELECT coalesce((SELECT r.range FROM fill_range r WHERE r.cycle_id = p_cycle), 'none')
$$;

-- 4. The «too few answers» sentence (0105). «No warning» may not say that everybody in some group has answered, whatever
--    one reader knows about their own forms or does to the lists:
--      * only the counted forms of the launch, so an added person or a late list changes nothing;
--      * a re-issue is not counted: it is carried out only for a form that was not sent, so its effect would tell;
--      * the warning needs two short groups more than one person can keep short alone (the largest number of groups in
--        which one person answers). Then «no warning» always leaves room for a short group nobody can point at.
CREATE OR REPLACE FUNCTION refresh_answers_warnings() RETURNS void
    LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp AS $$
DECLARE
    slot date := ((clock_timestamp() AT TIME ZONE 'Europe/Kyiv') - interval '9 hours')::date;
    since timestamptz := (slot + time '09:00') AT TIME ZONE 'Europe/Kyiv';
BEGIN
    INSERT INTO answers_warning (cycle_id, day, state)
    SELECT c.id, slot,
           CASE WHEN w.groups < greatest(5, w.one_person + 3) THEN 'small'
                WHEN w.short >= w.one_person + 2 THEN 'short' ELSE 'ok' END
      FROM cycle c
      CROSS JOIN LATERAL (
          WITH f AS (SELECT * FROM counted_forms(c.id) x WHERE x.role IN ('manager', 'peer', 'report')),
               g AS (SELECT f.reviewee, f.role, count(*) FILTER (WHERE f.sent) AS sent FROM f
                      GROUP BY f.reviewee, f.role HAVING count(*) >= 3),
               one AS (SELECT count(*) AS n FROM f JOIN g USING (reviewee, role) GROUP BY f.reviewer)
          SELECT (SELECT count(*) FROM g) AS groups, (SELECT count(*) FROM g WHERE g.sent < 3) AS short,
                 (SELECT coalesce(max(one.n), 0) FROM one) AS one_person) w
     WHERE c.kind = '360' AND c.status = 'launched' AND c.launched_at < since  -- first one at the first 09:00 after launch
       AND NOT EXISTS (SELECT 1 FROM answers_warning a WHERE a.cycle_id = c.id AND a.day >= slot)
    ON CONFLICT (cycle_id) DO UPDATE SET day = EXCLUDED.day, state = EXCLUDED.state;
END $$;

-- 5. «View as» (test and dev only) shows somebody else's pages, their own list of forms among them. While it is on, a
--    form is never shown as sent, declined or begun. A new column of these tables has to be added here too.
CREATE VIEW view_as.participant AS
    SELECT p.cycle_id, p.reviewee, p.reviewer, p.role, p.approved, p.nominated_by, false AS done, false AS declined
      FROM public.participant p;
CREATE VIEW view_as.issuance AS SELECT * FROM public.issuance WHERE false;
CREATE VIEW view_as.pulse_issuance AS SELECT * FROM public.pulse_issuance WHERE false;
GRANT SELECT ON view_as.participant, view_as.issuance, view_as.pulse_issuance TO surveys_web;
