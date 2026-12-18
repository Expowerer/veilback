-- Migration 0029 (U3-L leavers, K14 leak, K15 no admin grant to an open-cycle holder). No BEGIN/COMMIT.
--
-- K14: «report leak» flags every open (not yet aggregated) cycle whose split used the leaked key: one row per cycle and
-- holder. Two distinct holders on one cycle = it is abandoned (C4) by the aggregate job, see unopenable_cycles().
CREATE TABLE holder_leak (
    cycle_id    uuid NOT NULL REFERENCES cycle (id),
    email       text NOT NULL CHECK (email = lower(email)),
    fingerprint text NOT NULL CHECK (fingerprint ~ '^[0-9a-f]{64}$'),
    reported_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (cycle_id, email)
);
GRANT SELECT, INSERT ON holder_leak TO surveys_web;

-- C4: the published counts say why a cycle was abandoned (written by the aggregate job, which already has UPDATE).
ALTER TABLE published_counts ADD COLUMN abandon_reason text CHECK (abandon_reason IN ('holder_leak', 'holders_left'));

-- C4 / K14 / U3-L: closed, not yet aggregated cycles that can never be opened: two holders reported a leak, or two named
-- holders are gone from the directory copy (U3-L). The aggregate role cannot read holders or the directory, so a narrow
-- definer function returns only the cycle id, the reason and one holder email for the audit row.
CREATE FUNCTION unopenable_cycles() RETURNS TABLE (cycle_id uuid, reason text, holder text)
    LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp AS $$
    SELECT c.id,
           CASE WHEN l.n >= 2 THEN 'holder_leak' ELSE 'holders_left' END,
           CASE WHEN l.n >= 2 THEN l.last_email ELSE g.first_email END
      FROM cycle c
      CROSS JOIN LATERAL (SELECT count(*) AS n, (array_agg(x.email ORDER BY x.reported_at DESC))[1] AS last_email
                            FROM holder_leak x WHERE x.cycle_id = c.id) l
      CROSS JOIN LATERAL (SELECT count(*) AS n, min(h.email) AS first_email FROM cycle_holder h
                           WHERE h.cycle_id = c.id
                             AND NOT EXISTS (SELECT 1 FROM directory d WHERE lower(d.work_email) = h.email)) g
     WHERE c.status = 'closed' AND (l.n >= 2 OR g.n >= 2)
       AND NOT EXISTS (SELECT 1 FROM report r WHERE r.cycle_id = c.id)
       AND NOT EXISTS (SELECT 1 FROM published_counts p WHERE p.cycle_id = c.id AND p.destroyed > 0)
$$;
REVOKE ALL ON FUNCTION unopenable_cycles() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION unopenable_cycles() TO surveys_aggregate;

-- K15: the synced grant copy never carries `surveys_admin` for a named holder of a cycle that is not yet
-- unlocked/aggregated. The row is skipped (not an error: one refused grant must not stop the copy of every other grant)
-- and remembered in grant_refused so it is visible. It is copied by the first sync after the cycle is aggregated.
CREATE TABLE grant_refused (
    email           text NOT NULL,
    scope           text NOT NULL,
    first_refused_at timestamptz NOT NULL DEFAULT now(),
    last_refused_at  timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (email, scope)
);
GRANT SELECT ON grant_refused TO surveys_web;

CREATE FUNCTION directory_grant_no_admin_for_open_holder() RETURNS trigger
    LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp AS $$
BEGIN
    IF NEW.scope = 'surveys_admin' AND EXISTS (
           SELECT 1 FROM cycle_holder h JOIN cycle c ON c.id = h.cycle_id
            WHERE h.email = lower(NEW.email) AND c.status IN ('launched', 'closed')
              AND NOT EXISTS (SELECT 1 FROM report r WHERE r.cycle_id = c.id)
              AND NOT EXISTS (SELECT 1 FROM published_counts p WHERE p.cycle_id = c.id AND p.destroyed > 0)) THEN
        INSERT INTO grant_refused (email, scope) VALUES (lower(NEW.email), NEW.scope)
            ON CONFLICT (email, scope) DO UPDATE SET last_refused_at = now();
        RETURN NULL;
    END IF;
    RETURN NEW;
END;
$$;
CREATE TRIGGER directory_grant_no_admin_for_open_holder BEFORE INSERT OR UPDATE ON directory_grant
    FOR EACH ROW EXECUTE FUNCTION directory_grant_no_admin_for_open_holder();
