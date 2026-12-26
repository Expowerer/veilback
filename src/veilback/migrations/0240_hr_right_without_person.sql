-- Migration 0240 (an HR right whose address is not in the directory). No BEGIN/COMMIT (the applier wraps the file).
--
-- The sync keeps a right for an address the directory does not know, with `person_key` NULL. Such a right counts for
-- nobody: it protects no report and does not stop a launch (0191 copied it into a NOT NULL column).
CREATE OR REPLACE FUNCTION cycle_b_protect() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER
    SET search_path = pg_catalog, public, pg_temp AS $$
BEGIN
    IF OLD.status = 'draft' AND NEW.owner_rules THEN
        INSERT INTO cycle_protected_person (cycle_id, person_key)
        SELECT NEW.id, v.person_key FROM cycle_hr_viewer v WHERE v.cycle_id = NEW.id
        UNION SELECT NEW.id, g.person_key FROM directory_grant g WHERE g.scope = 'surveys_hr' AND g.person_key IS NOT NULL
        ON CONFLICT DO NOTHING;
    END IF;
    RETURN NEW;
END $$;

-- The same read in `access_facts` (0235, before it 0193 and 0233).
DO $$
DECLARE
    def text;
    newdef text;
BEGIN
    SELECT pg_get_functiondef('access_facts(uuid)'::regprocedure) INTO def;
    newdef := replace(def, 'g.scope = ''surveys_hr'' AND c.status = ''draft''',
                      'g.scope = ''surveys_hr'' AND g.person_key IS NOT NULL AND c.status = ''draft''');
    IF newdef = def THEN
        RAISE EXCEPTION 'access_facts has an unexpected shape';
    END IF;
    EXECUTE newdef;
END $$;
