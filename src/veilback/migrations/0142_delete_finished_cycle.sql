-- Migration 0142 (delete a finished cycle). No BEGIN/COMMIT (the applier wraps the file).
--
-- Only an archived 360 cycle (so published or cancelled, 0089), by its typed name. Everything of the cycle goes: reports,
-- participants, questions, receipts, what is left of answers and keys. Its audit rows move to `cycle_change`, which has
-- no foreign key and outlives the cycle, as for a deleted draft (0076), without the people their details name. Never a
-- running or closed one, for any role.

-- An audit line without the people in it. A list of peers and a person added later are named at the end of the line, which
-- may be cut in the middle of an address; a support search holds whatever was typed. Any other address is replaced.
CREATE FUNCTION audit_without_people(p_action text, p_detail text) RETURNS text LANGUAGE sql IMMUTABLE
    SET search_path = pg_catalog, public, pg_temp AS $$
    SELECT CASE WHEN p_action = 'support_lookup' THEN ''
                WHEN p_action = 'late_add' THEN split_part(p_detail, ':', 1)
                WHEN p_detail LIKE 'peer list approved (%' THEN split_part(p_detail, ':', 1)
                ELSE regexp_replace(coalesce(p_detail, ''), '[^[:space:]<>(),;:"→]+@[^[:space:]<>(),;:"→]*', '[address]', 'g') END
$$;
REVOKE ALL ON FUNCTION audit_without_people(text, text) FROM PUBLIC;

-- The rules that keep the keys and old report versions of a launched cycle give way to this one function only. The
-- ticket lives inside its transaction; no other role can write one.
CREATE TABLE cycle_delete_ticket (
    xid   xid8 NOT NULL,
    cycle uuid NOT NULL,
    PRIMARY KEY (xid, cycle)
);
CREATE FUNCTION cycle_delete_open(p_cycle uuid) RETURNS boolean LANGUAGE sql STABLE SECURITY DEFINER
    SET search_path = pg_catalog, public, pg_temp AS $$
    SELECT EXISTS (SELECT 1 FROM cycle_delete_ticket t WHERE t.xid = pg_current_xact_id_if_assigned() AND t.cycle = p_cycle)
$$;  -- executable by everybody: the triggers below ask it as whoever deletes, and it says nothing else

-- Each of the three rules as it was, with its DELETE part in a trigger of its own that asks for the ticket.
DROP TRIGGER cycle_key_frozen ON cycle_key;
CREATE TRIGGER cycle_key_frozen BEFORE INSERT OR UPDATE ON cycle_key FOR EACH ROW EXECUTE FUNCTION cycle_keys_frozen();
CREATE TRIGGER cycle_key_frozen_delete BEFORE DELETE ON cycle_key FOR EACH ROW
    WHEN (NOT cycle_delete_open(OLD.cycle_id)) EXECUTE FUNCTION cycle_keys_frozen();
DROP TRIGGER cycle_role_key_frozen ON cycle_role_key;
CREATE TRIGGER cycle_role_key_frozen BEFORE INSERT OR UPDATE ON cycle_role_key
    FOR EACH ROW EXECUTE FUNCTION cycle_keys_frozen();
CREATE TRIGGER cycle_role_key_frozen_delete BEFORE DELETE ON cycle_role_key FOR EACH ROW
    WHEN (NOT cycle_delete_open(OLD.cycle_id)) EXECUTE FUNCTION cycle_keys_frozen();
DROP TRIGGER report_version_readonly ON report_version;
CREATE TRIGGER report_version_readonly BEFORE UPDATE ON report_version
    FOR EACH ROW EXECUTE FUNCTION report_version_readonly();
CREATE TRIGGER report_version_readonly_delete BEFORE DELETE ON report_version FOR EACH ROW
    WHEN (NOT cycle_delete_open(OLD.cycle_id)) EXECUTE FUNCTION report_version_readonly();

-- Whoever deletes, the owner included: the row of a launched cycle goes only through the function.
CREATE FUNCTION cycle_delete_guard() RETURNS trigger LANGUAGE plpgsql SET search_path = pg_catalog, public, pg_temp AS $$
BEGIN
    IF OLD.archived_at IS NULL OR OLD.status NOT IN ('released', 'abandoned') OR NOT cycle_delete_open(OLD.id) THEN
        RAISE EXCEPTION 'only an archived cycle is deleted, by delete_finished_cycle';
    END IF;
    RETURN OLD;
END $$;
REVOKE ALL ON FUNCTION cycle_delete_guard() FROM PUBLIC;
CREATE TRIGGER cycle_delete_guard BEFORE DELETE ON cycle FOR EACH ROW
    WHEN (OLD.status <> 'draft') EXECUTE FUNCTION cycle_delete_guard();

-- Returns a short code; 'ok' is the only success. Call under the transition lock, as every change of a cycle's state.
-- The tables are read from the catalog (every table with a `cycle_id`, children first), so a table added later is not
-- forgotten; a child without that column would make the delete fail, not leave data behind.
CREATE FUNCTION delete_finished_cycle(p_cycle uuid, p_actor text, p_name text) RETURNS text
    LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp AS $$
DECLARE
    c cycle%ROWTYPE;
    todo oid[];
    tab oid;
BEGIN
    SELECT * INTO c FROM cycle WHERE id = p_cycle FOR UPDATE;
    IF NOT FOUND THEN RETURN 'not_found'; END IF;
    IF c.kind <> '360' OR c.status NOT IN ('released', 'abandoned') THEN RETURN 'not_finished'; END IF;
    IF c.archived_at IS NULL THEN RETURN 'not_archived'; END IF;
    IF p_name IS DISTINCT FROM c.name THEN RETURN 'name'; END IF;
    INSERT INTO cycle_change (cycle_id, action, actor, detail, at)
        SELECT a.cycle_id, 'cycle_history', a.actor, left(a.action || ': ' || audit_without_people(a.action, a.detail), 500), a.at
          FROM cycle_audit a WHERE a.cycle_id = p_cycle ORDER BY a.id;
    INSERT INTO cycle_change (cycle_id, action, actor, detail) VALUES (p_cycle, 'delete_cycle', p_actor, c.status || ': ' || c.name);
    INSERT INTO cycle_delete_ticket VALUES (pg_current_xact_id(), p_cycle);

    DELETE FROM unlock_share s USING unlock_window w WHERE w.id = s.window_id AND w.cycle_id = p_cycle;
    SELECT array_agg(t.oid) INTO todo
      FROM pg_class t JOIN pg_attribute a ON a.attrelid = t.oid AND a.attname = 'cycle_id' AND NOT a.attisdropped
     WHERE t.relnamespace = 'public'::regnamespace AND t.relkind = 'r'
       AND t.oid NOT IN ('cycle_change'::regclass, 'retention_purge_record'::regclass);  -- the records that stay
    WHILE cardinality(todo) > 0 LOOP
        SELECT t INTO tab FROM unnest(todo) t
         WHERE NOT EXISTS (SELECT 1 FROM pg_constraint k WHERE k.contype = 'f' AND k.confrelid = t
                            AND k.conrelid <> t AND k.conrelid = ANY (todo))
         ORDER BY t LIMIT 1;
        IF tab IS NULL THEN RAISE EXCEPTION 'the tables of a cycle refer to each other in a circle'; END IF;
        EXECUTE format('DELETE FROM %s WHERE cycle_id = $1', tab::regclass) USING p_cycle;
        todo := array_remove(todo, tab);
    END LOOP;
    DELETE FROM cycle WHERE id = p_cycle;
    DELETE FROM cycle_delete_ticket WHERE cycle = p_cycle;
    RETURN 'ok';
END $$;
REVOKE ALL ON FUNCTION delete_finished_cycle(uuid, text, text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION delete_finished_cycle(uuid, text, text) TO surveys_web;
