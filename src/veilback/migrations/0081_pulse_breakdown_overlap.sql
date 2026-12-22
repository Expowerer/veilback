-- Migration 0081 (pulse: two different breakdowns over the same people are never open to subtraction).
-- No BEGIN/COMMIT (the applier wraps the file).
--
-- Two waves over the same people, one broken down by department and one by location, can be subtracted from each other,
-- down to a group below the threshold. So a wave with a breakdown does not launch while a wave with ANOTHER breakdown that
-- shares at least one person of the frozen audience is launched, or was launched in the last 30 days and not abandoned.
-- The breakdown of a launched wave is what its frame says (no frame = none, whatever dimension the draft chose).

-- The waves that stand in the way of p_cycle: series name, their dimension, the first day p_cycle may launch, and whether
-- they are still open. No person is returned. For a draft with no frame yet (the warning on its page) the wave is what a
-- launch would make it: its chosen dimension and the people it is set to ask (0078).
CREATE FUNCTION pulse_breakdown_conflicts(p_cycle uuid)
RETURNS TABLE (series text, dim text, free_on date, is_open boolean)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp AS $$
    WITH mine AS (
        SELECT coalesce(
            (SELECT f.dim FROM pulse_segment_frame f WHERE f.cycle_id = p_cycle LIMIT 1),
            (SELECT nullif(w.seg_dim, 'none') FROM pulse_wave w JOIN cycle c ON c.id = w.cycle_id
              WHERE w.cycle_id = p_cycle AND c.status = 'draft')) AS dim
    ), people AS (
        SELECT a.person_key FROM pulse_audience a WHERE a.cycle_id = p_cycle
        UNION ALL
        SELECT d.person_key FROM directory d JOIN pulse_wave w ON w.cycle_id = p_cycle
         WHERE d.person_key IS NOT NULL AND NOT EXISTS (SELECT 1 FROM pulse_audience a WHERE a.cycle_id = p_cycle)
           AND (w.audience_kind = 'all'
                OR EXISTS (SELECT 1 FROM pulse_audience_pick k WHERE k.cycle_id = p_cycle
                            AND k.value = CASE w.audience_kind WHEN 'people' THEN d.person_key
                                          ELSE coalesce(nullif(btrim(left(btrim(d.department), 200)), ''), 'Без підрозділу') END))
    )
    SELECT s.name, o.dim,
           greatest(((coalesce(c.launched_at, now()) + interval '30 days') AT TIME ZONE 'Europe/Kyiv')::date,
                    CASE WHEN c.status = 'launched' THEN w.closes_on END) + 1,
           c.status = 'launched'
      FROM mine
      JOIN cycle c ON c.id <> p_cycle
       AND (c.status = 'launched' OR (c.status NOT IN ('draft', 'abandoned')
                                      AND coalesce(c.launched_at, now()) > now() - interval '30 days'))
      JOIN pulse_wave w ON w.cycle_id = c.id
      JOIN pulse_series s ON s.id = w.series_id
      CROSS JOIN LATERAL (SELECT f.dim FROM pulse_segment_frame f WHERE f.cycle_id = c.id LIMIT 1) o
     WHERE o.dim <> mine.dim
       -- a destroyed roster cannot be compared: it counts as the same people
       AND (NOT EXISTS (SELECT 1 FROM pulse_audience a WHERE a.cycle_id = c.id)
            OR EXISTS (SELECT 1 FROM pulse_audience a JOIN people p ON p.person_key = a.person_key WHERE a.cycle_id = c.id))
     ORDER BY 3 DESC, 1
$$;
REVOKE ALL ON FUNCTION pulse_breakdown_conflicts(uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION pulse_breakdown_conflicts(uuid) TO surveys_web;

-- Totals can be subtracted too, once an audience can be chosen (0078): the whole company and the company without one
-- person. So when either audience was chosen, the wave does not launch if the two differ by 1 to 4 people (fewer than
-- K_SEG) on one side. The people of an aggregated wave are gone, only their number is left: then the numbers are compared.
CREATE FUNCTION pulse_audience_conflicts(p_cycle uuid)
RETURNS TABLE (series text, free_on date)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp AS $$
    SELECT s.name, greatest(((coalesce(c.launched_at, now()) + interval '30 days') AT TIME ZONE 'Europe/Kyiv')::date,
                            CASE WHEN c.status = 'launched' THEN w.closes_on END) + 1
      FROM pulse_wave m
      JOIN cycle c ON c.id <> m.cycle_id
       AND (c.status = 'launched' OR (c.status NOT IN ('draft', 'abandoned')
                                      AND coalesce(c.launched_at, now()) > now() - interval '30 days'))
      JOIN pulse_wave w ON w.cycle_id = c.id
      JOIN pulse_series s ON s.id = w.series_id
      CROSS JOIN LATERAL (
        SELECT count(*) FILTER (WHERE a.person_key IS NOT NULL AND b.person_key IS NOT NULL) AS both_in,
               count(*) FILTER (WHERE b.person_key IS NULL) AS mine_only,
               count(*) FILTER (WHERE a.person_key IS NULL) AS theirs_only
          FROM (SELECT person_key FROM pulse_audience WHERE cycle_id = m.cycle_id) a
          FULL JOIN (SELECT person_key FROM pulse_audience WHERE cycle_id = w.cycle_id) b USING (person_key)) d
     WHERE m.cycle_id = p_cycle AND NOT (m.audience_kind = 'all' AND w.audience_kind = 'all')
       AND CASE WHEN d.both_in + d.theirs_only = 0 THEN abs(m.audience_count - w.audience_count) BETWEEN 1 AND 4
                ELSE d.both_in > 0 AND (d.mine_only BETWEEN 1 AND 4 OR d.theirs_only BETWEEN 1 AND 4) END
     ORDER BY 2 DESC, 1
$$;
REVOKE ALL ON FUNCTION pulse_audience_conflicts(uuid) FROM PUBLIC;

-- The refusal itself. The lock lets one wave launch at a time: the second one looks after the first has
-- committed. That needs a fresh snapshot per statement, so any other isolation level is refused.
CREATE FUNCTION pulse_launch_overlap() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER
    SET search_path = pg_catalog, public, pg_temp AS $$
DECLARE
    found_waves text;
BEGIN
    IF NEW.kind <> 'pulse' THEN
        RETURN NEW;
    END IF;
    IF current_setting('transaction_isolation') <> 'read committed' THEN
        RAISE EXCEPTION 'a pulse wave launches in a read committed transaction only';
    END IF;
    PERFORM pg_advisory_xact_lock(715360102);
    SELECT jsonb_agg(to_jsonb(x))::text INTO found_waves FROM pulse_breakdown_conflicts(NEW.id) x;
    IF found_waves IS NOT NULL THEN
        RAISE EXCEPTION 'another breakdown of the same people is open or recent' USING ERRCODE = 'SV302', DETAIL = found_waves;
    END IF;
    SELECT jsonb_agg(to_jsonb(x))::text INTO found_waves FROM pulse_audience_conflicts(NEW.id) x;
    IF found_waves IS NOT NULL THEN
        RAISE EXCEPTION 'almost the same people are asked in another wave' USING ERRCODE = 'SV303', DETAIL = found_waves;
    END IF;
    RETURN NEW;
END $$;
REVOKE ALL ON FUNCTION pulse_launch_overlap() FROM PUBLIC;
CREATE TRIGGER pulse_launch_overlap BEFORE UPDATE ON cycle FOR EACH ROW
    WHEN (NEW.status = 'launched' AND OLD.status IS DISTINCT FROM 'launched')
    EXECUTE FUNCTION pulse_launch_overlap();
