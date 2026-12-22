-- Migration 0062 (no admin grant to a seated holder: match the person too). No BEGIN/COMMIT (the applier wraps the file).
--
-- The 0029 rule skips a `surveys_admin` grant for a holder of a cycle that is not yet unlocked / aggregated, but it compared
-- addresses only. A holder whose address changed after launch still holds the seat (cycle_holder.person_key, 0046), so the
-- grant to the new address went through. ONE change to the 0029 definition: the seat also matches by the person the grant is
-- issued to. The address match stays. A system seat (test keys) has no person key and never matches by person.
-- CREATE OR REPLACE keeps the trigger.
CREATE OR REPLACE FUNCTION directory_grant_no_admin_for_open_holder() RETURNS trigger
    LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp AS $$
BEGIN
    IF NEW.scope = 'surveys_admin' AND EXISTS (
           SELECT 1 FROM cycle_holder h JOIN cycle c ON c.id = h.cycle_id
            WHERE (h.email = lower(NEW.email) OR h.person_key = NEW.person_key) AND c.status IN ('launched', 'closed')
              AND NOT EXISTS (SELECT 1 FROM report r WHERE r.cycle_id = c.id)
              AND NOT EXISTS (SELECT 1 FROM published_counts p WHERE p.cycle_id = c.id AND p.destroyed > 0)) THEN
        INSERT INTO grant_refused (email, scope) VALUES (lower(NEW.email), NEW.scope)
            ON CONFLICT (email, scope) DO UPDATE SET last_refused_at = now();
        RETURN NULL;
    END IF;
    RETURN NEW;
END;
$$;
