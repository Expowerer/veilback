-- Migration 0203 (participation in a cycle with the new rules is counted at two moments, from a fixed base). No
-- BEGIN/COMMIT (the applier wraps the file).
--
-- A cycle with `owner_rules` gives forms out when a list is approved, so «the forms of the launch» (0180) can be none. Its
-- share of sent forms is counted only at two moments, the middle of the time and 3 days before the deadline, and once more
-- after the close. The base is the forms given out before the first count, fixed then: a form given out later never moves
-- it. One border, 40 %: the page, the admins' letter and the letter to managers read the same stored word, so none of them
-- can say more than the others, and nothing changes between the counts. The first count fixes the days of both counts and
-- whether there are too few people for a word at all: an extension after it moves only the letters, never repeats or adds
-- a count. Before the first count the days follow the deadline. A form HR marked as done leaves the base.
-- Older cycles keep the daily count of 0180.
-- When the last extension (`extended_from`) was made: the reminder of «the next day» depends on it.
ALTER TABLE cycle ADD COLUMN extended_at timestamptz;
CREATE OR REPLACE VIEW view_as.cycle AS SELECT * FROM public.cycle;  -- see 0061
CREATE FUNCTION cycle_extension_time() RETURNS trigger LANGUAGE plpgsql SET search_path = pg_catalog AS $$
BEGIN
    NEW.extended_at := CASE WHEN NEW.extended_from IS NULL THEN NULL
                            WHEN NEW.extended_from IS DISTINCT FROM OLD.extended_from THEN clock_timestamp()
                            ELSE OLD.extended_at END;
    RETURN NEW;
END $$;
REVOKE ALL ON FUNCTION cycle_extension_time() FROM PUBLIC;
CREATE TRIGGER cycle_extension_time BEFORE UPDATE ON cycle FOR EACH ROW EXECUTE FUNCTION cycle_extension_time();

ALTER TABLE fill_range DROP CONSTRAINT fill_range_range_check;
ALTER TABLE fill_range ADD CONSTRAINT fill_range_range_check CHECK (range IN ('few', 'less', 'half', 'low', 'enough'));

CREATE TABLE fill_moment (
    cycle_id uuid NOT NULL REFERENCES cycle (id) ON DELETE CASCADE,
    moment   text NOT NULL CHECK (moment IN ('middle', 'near', 'final')),
    day      date NOT NULL,  -- planned (fixed at the first count), then the 09:00 Kyiv slot it was counted for
    range    text CHECK (range IN ('few', 'low', 'enough')),
    PRIMARY KEY (cycle_id, moment)
);
GRANT SELECT ON fill_moment TO surveys_notify;

-- Written by the count only; no application role reads it.
CREATE TABLE fill_base (
    cycle_id uuid NOT NULL,
    reviewee text NOT NULL,
    reviewer text NOT NULL,
    role     text NOT NULL,
    PRIMARY KEY (cycle_id, reviewee, reviewer, role),
    FOREIGN KEY (cycle_id, reviewee, reviewer, role) REFERENCES participant (cycle_id, reviewee, reviewer, role)
        ON UPDATE CASCADE ON DELETE CASCADE
);

-- A weekend date moved back to the Friday, as the reminders do.
CREATE FUNCTION workday_back(p_day date) RETURNS date LANGUAGE sql IMMUTABLE SET search_path = pg_catalog AS $$
    SELECT p_day - CASE extract(isodow FROM p_day) WHEN 6 THEN 1 WHEN 7 THEN 2 ELSE 0 END
$$;
REVOKE ALL ON FUNCTION workday_back(date) FROM PUBLIC;

-- 'few' | 'low' (40 % or less of the forms are sent) | 'enough' for the base as it is now. Cancelled forms are gone with
-- their rows; declined ones and those HR marked as done are left out. `p_few` = what the first count decided about «few»
-- (NULL at the first count itself): a later refusal never turns a word into «few» or back.
CREATE FUNCTION fill_of_base(p_cycle uuid, p_few boolean DEFAULT NULL) RETURNS text LANGUAGE sql STABLE SET search_path = pg_catalog, public, pg_temp AS $$
    SELECT CASE WHEN coalesce(p_few, count(*) < 10 OR 4 * coalesce(max(x.n), 0) > coalesce(sum(x.n), 0)) THEN 'few'
                WHEN 5 * coalesce(sum(x.sent), 0) <= 2 * coalesce(sum(x.n), 0) THEN 'low' ELSE 'enough' END
      FROM (SELECT count(*) AS n, count(*) FILTER (WHERE p.done) AS sent
              FROM fill_base b
              JOIN participant p ON (p.cycle_id, p.reviewee, p.reviewer, p.role) = (b.cycle_id, b.reviewee, b.reviewer, b.role)
             WHERE b.cycle_id = p_cycle AND p.approved AND NOT p.declined
               AND NOT EXISTS (SELECT 1 FROM hr_marked_done h WHERE (h.cycle_id, h.reviewee, h.reviewer, h.role)
                                                                  = (p.cycle_id, p.reviewee, p.reviewer, p.role))
             GROUP BY lower(p.reviewer)) x
$$;
REVOKE ALL ON FUNCTION fill_of_base(uuid, boolean) FROM PUBLIC;

-- `p_now` exists for tests; no role but the owner may call this, the mail job goes through `refresh_fill_ranges()`.
CREATE FUNCTION refresh_fill_counts(p_now timestamptz) RETURNS void LANGUAGE plpgsql
    SET search_path = pg_catalog, public, pg_temp AS $$
DECLARE
    slot date := ((p_now AT TIME ZONE 'Europe/Kyiv') - interval '9 hours')::date;
    c record;
    moments text[];
    word text;
    few boolean;
BEGIN
    FOR c IN
        SELECT x.id, x.status, x.closes_at,
               (CASE WHEN x.real_run THEN a.announced_at ELSE x.launched_at END AT TIME ZONE 'Europe/Kyiv')::date AS first,
               (x.closes_at AT TIME ZONE 'Europe/Kyiv')::date AS last
          FROM cycle x LEFT JOIN cycle_code_announced a ON a.cycle_id = x.id
         WHERE x.kind = '360' AND x.owner_rules AND x.status IN ('launched', 'closed', 'released')
         FOR SHARE OF x
    LOOP
        IF c.status = 'launched' THEN
            -- no count before the announcement of a real cycle, nor after the deadline
            CONTINUE WHEN c.first IS NULL OR c.last IS NULL OR p_now >= c.closes_at;
            -- one count a day at most
            CONTINUE WHEN EXISTS (SELECT 1 FROM fill_moment f
                                   WHERE f.cycle_id = c.id AND f.day = slot AND f.range IS NOT NULL);
            IF NOT EXISTS (SELECT 1 FROM fill_moment f WHERE f.cycle_id = c.id) THEN  -- the first count fixes both days
                INSERT INTO fill_moment (cycle_id, moment, day)
                SELECT c.id, m.name, m.day
                  FROM (VALUES ('middle', workday_back(c.first + (c.last - c.first) / 2)),
                               ('near', workday_back(c.last - 3))) AS m(name, day)
                 WHERE m.day > c.first
                   AND (workday_back(c.first + (c.last - c.first) / 2) BETWEEN c.first + 1 AND slot
                        OR workday_back(c.last - 3) BETWEEN c.first + 1 AND slot);
            END IF;
        ELSE
            CONTINUE WHEN EXISTS (SELECT 1 FROM fill_moment f WHERE f.cycle_id = c.id AND f.moment = 'final');
            INSERT INTO fill_moment (cycle_id, moment, day) VALUES (c.id, 'final', slot);
        END IF;
        SELECT coalesce(array_agg(f.moment), '{}') INTO moments FROM fill_moment f
         WHERE f.cycle_id = c.id AND f.range IS NULL AND f.day <= slot
           AND (f.moment = 'final') = (c.status <> 'launched');
        CONTINUE WHEN cardinality(moments) = 0;
        SELECT bool_or(f.range = 'few') INTO few FROM fill_moment f WHERE f.cycle_id = c.id AND f.range IS NOT NULL;
        IF NOT EXISTS (SELECT 1 FROM fill_base b WHERE b.cycle_id = c.id) THEN  -- the first count fixes it
            INSERT INTO fill_base (cycle_id, reviewee, reviewer, role)
            SELECT p.cycle_id, p.reviewee, p.reviewer, p.role FROM participant p
             WHERE p.cycle_id = c.id AND p.approved AND NOT form_cannot_count(p.cycle_id, p.reviewer)
            ON CONFLICT DO NOTHING;
        END IF;
        word := fill_of_base(c.id, few);
        UPDATE fill_moment SET day = slot, range = word WHERE cycle_id = c.id AND moment = ANY(moments);
        INSERT INTO fill_range (cycle_id, day, range, final) VALUES (c.id, slot, word, c.status <> 'launched')
        ON CONFLICT (cycle_id) DO UPDATE SET day = EXCLUDED.day, range = EXCLUDED.range, final = EXCLUDED.final;
    END LOOP;
END $$;
REVOKE ALL ON FUNCTION refresh_fill_counts(timestamptz) FROM PUBLIC;

-- The 0180 function: the daily count for cycles launched before the new rules, the two counts for the others.
CREATE OR REPLACE FUNCTION refresh_fill_ranges() RETURNS void LANGUAGE plpgsql SECURITY DEFINER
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
     WHERE c.kind = '360' AND NOT c.owner_rules
       AND ((c.status = 'launched' AND c.launched_at < since AND (r.day IS NULL OR r.day < slot))
            OR (c.status IN ('closed', 'released') AND NOT coalesce(r.final, false)))
    ON CONFLICT (cycle_id) DO UPDATE SET day = EXCLUDED.day, range = EXCLUDED.range, final = EXCLUDED.final;
    PERFORM refresh_fill_counts(clock_timestamp());
END $$;

-- Who gets «few forms are filled in»: the managers of the people of a cycle, whether or not anything was given out yet.
-- Nothing about answers: the same list whatever anybody sent.
CREATE FUNCTION low_participation_managers(p_cycle uuid) RETURNS TABLE (email text) LANGUAGE sql STABLE SECURITY DEFINER
    SET search_path = pg_catalog, public, pg_temp AS $$
    SELECT DISTINCT lower(p.reviewer) FROM participant p
     WHERE p.cycle_id = p_cycle AND p.role IN ('manager', 'manager2')
       AND EXISTS (SELECT 1 FROM directory d WHERE lower(d.work_email) = lower(p.reviewer))
$$;
REVOKE ALL ON FUNCTION low_participation_managers(uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION low_participation_managers(uuid) TO surveys_notify;
GRANT SELECT (low_letter, extended_from, extended_at, forms_together) ON cycle TO surveys_notify;
