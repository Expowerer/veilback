-- Migration 0063 (a holder key belongs to a person, not to an address). No BEGIN/COMMIT (the applier wraps the file).
--
-- holder_key had only the address (0016). After a holder left, a new person given the same address and the key-holder right
-- was offered the old key as their own: a share wrapped to it could be opened by the departed person's file only. The key
-- now records the PERSON at that address when it is registered (as cycle_holder does since 0046); the web app offers a key
-- only to that person. surveys_web has no UPDATE on the column, and the insert trigger overwrites whatever is sent.
-- Backfill: the person at the address now, so the keys of unchanged people keep working.
ALTER TABLE holder_key ADD COLUMN person_key text;
UPDATE holder_key k SET person_key = (SELECT d.person_key FROM directory d WHERE lower(d.work_email) = k.email);

CREATE FUNCTION holder_key_person() RETURNS trigger LANGUAGE plpgsql
    SET search_path = pg_catalog, public, pg_temp AS $$
BEGIN
    NEW.person_key := (SELECT d.person_key FROM directory d WHERE lower(d.work_email) = lower(NEW.email));
    RETURN NEW;
END $$;
CREATE TRIGGER holder_key_person BEFORE INSERT ON holder_key
    FOR EACH ROW EXECUTE FUNCTION holder_key_person();
