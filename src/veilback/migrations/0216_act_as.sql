-- Migration 0216 («Діяти як…», docs/test-mode.md: test and dev mode only). No BEGIN/COMMIT (the applier wraps the file).
--
-- The web app decides who may act and what is allowed meanwhile; the database is the second lock:
--   1. real_cycle_seen: a cycle was once launched as real here. Never taken back. With it nobody acts as anybody.
--   2. act_as_session: who acts as whom and until when. The cookie holds only the id. No role has a right on the table.
--   3. A connection that serves an acting request carries its id in `surveys.act_as`. With it the tables of the key
--      holders, of sign-in, rights, the assistant and hand-sent mail refuse, and an answer permit marks its cycle.
--   4. Journal: start, stop, and one line per state-changing request that names no address and no form.

-- 1. ------------------------------------------------------------------------------------------------------------------
CREATE TABLE real_cycle_seen (
    one      boolean PRIMARY KEY DEFAULT true CHECK (one),
    first_at timestamptz NOT NULL DEFAULT now()
);
-- also a cycle that is already deleted: 0142 keeps its journal in cycle_change ('launch: real launch, ...')
INSERT INTO real_cycle_seen (one)
SELECT true WHERE EXISTS (SELECT 1 FROM cycle WHERE real_run)
    OR EXISTS (SELECT 1 FROM cycle_audit WHERE action = 'launch' AND detail LIKE 'real launch%')
    OR EXISTS (SELECT 1 FROM cycle_change WHERE detail LIKE 'launch: real launch%');

CREATE FUNCTION real_cycle_seen_mark() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER
    SET search_path = pg_catalog, public, pg_temp AS $$
BEGIN
    INSERT INTO real_cycle_seen (one) VALUES (true) ON CONFLICT DO NOTHING;
    RETURN NULL;
END $$;
REVOKE ALL ON FUNCTION real_cycle_seen_mark() FROM PUBLIC;
CREATE TRIGGER real_cycle_seen_insert AFTER INSERT ON cycle FOR EACH ROW
    WHEN (NEW.real_run) EXECUTE FUNCTION real_cycle_seen_mark();
CREATE TRIGGER real_cycle_seen_update AFTER UPDATE ON cycle FOR EACH ROW
    WHEN (NEW.real_run AND NOT OLD.real_run) EXECUTE FUNCTION real_cycle_seen_mark();

CREATE FUNCTION real_cycle_seen_kept() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION 'the mark of a real cycle is never taken back';
END $$;
REVOKE ALL ON FUNCTION real_cycle_seen_kept() FROM PUBLIC;
CREATE TRIGGER real_cycle_seen_kept BEFORE UPDATE OR DELETE OR TRUNCATE ON real_cycle_seen
    FOR EACH STATEMENT EXECUTE FUNCTION real_cycle_seen_kept();

CREATE FUNCTION act_as_possible() RETURNS boolean LANGUAGE sql STABLE SECURITY DEFINER
    SET search_path = pg_catalog, public, pg_temp AS $$
    SELECT NOT EXISTS (SELECT 1 FROM real_cycle_seen) AND NOT EXISTS (SELECT 1 FROM cycle WHERE real_run)
$$;

-- 2. ------------------------------------------------------------------------------------------------------------------
CREATE TABLE act_as_session (
    id           uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    admin_person text NOT NULL,
    acted_person text NOT NULL,
    started_at   timestamptz NOT NULL DEFAULT now(),
    expires_at   timestamptz NOT NULL,
    stopped_at   timestamptz,
    CHECK (admin_person <> acted_person),
    CHECK (expires_at > started_at AND expires_at <= started_at + interval '8 hours')
);
CREATE UNIQUE INDEX act_as_session_one_live ON act_as_session (admin_person) WHERE stopped_at IS NULL;

-- The journal: three actions that belong to no cycle. Both lists are read from the live constraints, as in 0170.
DO $$
DECLARE
    con text;
    def text;
    newdef text;
BEGIN
    FOREACH con IN ARRAY ARRAY['cycle_audit_action_check', 'cycle_audit_cycle_or_view_as'] LOOP
        SELECT pg_get_constraintdef(oid) INTO def FROM pg_constraint
         WHERE conname = con AND conrelid = 'cycle_audit'::regclass;
        newdef := regexp_replace(def, '\](\)+)\s*$',
                                 ', ''act_as_start''::text, ''act_as_stop''::text, ''act_as_request''::text]\1');
        IF def IS NULL OR newdef = def THEN
            RAISE EXCEPTION '% has an unexpected shape: %', con, def;
        END IF;
        EXECUTE format('ALTER TABLE cycle_audit DROP CONSTRAINT %I', con);
        EXECUTE format('ALTER TABLE cycle_audit ADD CONSTRAINT %I %s', con, newdef);
    END LOOP;
END $$;

-- The acted person's current address while the acting is alive, else NULL. `p_admin` is the signed-in address: the acting
-- belongs to that person only, and they must still hold surveys_admin.
CREATE FUNCTION act_as_person(p_id uuid, p_admin text) RETURNS text LANGUAGE sql STABLE SECURITY DEFINER
    SET search_path = pg_catalog, public, pg_temp AS $$
    SELECT lower(who.work_email)
      FROM act_as_session s
      JOIN directory adm ON adm.person_key = s.admin_person AND lower(adm.work_email) = lower(p_admin)
      JOIN directory who ON who.person_key = s.acted_person
     WHERE s.id = p_id AND s.stopped_at IS NULL AND s.expires_at > now() AND act_as_possible()
       AND EXISTS (SELECT 1 FROM directory_grant g WHERE g.person_key = s.admin_person AND g.scope = 'surveys_admin')
$$;

CREATE FUNCTION act_as_stop(p_id uuid) RETURNS boolean LANGUAGE plpgsql SECURITY DEFINER
    SET search_path = pg_catalog, public, pg_temp AS $$
DECLARE
    s act_as_session%ROWTYPE;
BEGIN
    UPDATE act_as_session SET stopped_at = now() WHERE id = p_id AND stopped_at IS NULL RETURNING * INTO s;
    IF NOT FOUND THEN RETURN false; END IF;
    INSERT INTO cycle_audit (cycle_id, action, actor, detail)
    SELECT NULL, 'act_as_stop',
           coalesce((SELECT min(lower(d.work_email)) FROM directory d WHERE d.person_key = s.admin_person), '(left)'),
           left('як ' || coalesce((SELECT min(lower(d.work_email)) FROM directory d WHERE d.person_key = s.acted_person), '(left)'), 200);
    RETURN true;
END $$;

-- NULL = refused. An acting of the same admin that still runs ends here, so an old cookie in another browser is dead.
CREATE FUNCTION act_as_start(p_admin text, p_target text, p_seconds int) RETURNS uuid LANGUAGE plpgsql SECURITY DEFINER
    SET search_path = pg_catalog, public, pg_temp AS $$
DECLARE
    adm directory%ROWTYPE;
    who directory%ROWTYPE;
    old uuid;
    new_id uuid;
BEGIN
    IF NOT act_as_possible() OR p_seconds IS NULL OR p_seconds NOT BETWEEN 60 AND 28800 THEN RETURN NULL; END IF;
    SELECT * INTO adm FROM directory WHERE lower(work_email) = lower(p_admin) AND person_key IS NOT NULL;
    IF NOT FOUND OR NOT EXISTS (SELECT 1 FROM directory_grant g WHERE g.person_key = adm.person_key
                                 AND g.scope = 'surveys_admin') THEN RETURN NULL; END IF;
    SELECT * INTO who FROM directory d WHERE lower(d.work_email) = lower(p_target) AND d.person_key IS NOT NULL
       -- a person added by hand who has not joined yet cannot sign in either (0151)
       AND NOT EXISTS (SELECT 1 FROM manual_person m WHERE m.person_key = d.person_key AND m.joined_at IS NULL);
    IF NOT FOUND OR who.person_key = adm.person_key THEN RETURN NULL; END IF;
    FOR old IN SELECT id FROM act_as_session WHERE admin_person = adm.person_key AND stopped_at IS NULL LOOP
        PERFORM act_as_stop(old);
    END LOOP;
    DELETE FROM act_as_session WHERE stopped_at < now() - interval '7 days';  -- the journal is what stays
    INSERT INTO act_as_session (admin_person, acted_person, expires_at)
        VALUES (adm.person_key, who.person_key, now() + make_interval(secs => p_seconds)) RETURNING id INTO new_id;
    INSERT INTO cycle_audit (cycle_id, action, actor, detail)
        VALUES (NULL, 'act_as_start', lower(adm.work_email), left('як ' || lower(who.work_email), 200));
    RETURN new_id;
END $$;

-- One line per state-changing request: the admin and the acted person, nothing about what was asked. The time is cut to
-- the hour: the journal must not order the permits of a pulse wave, which keep no time on purpose (0054).
CREATE FUNCTION act_as_request(p_id uuid, p_admin text) RETURNS boolean LANGUAGE plpgsql SECURITY DEFINER
    SET search_path = pg_catalog, public, pg_temp AS $$
DECLARE
    who text := act_as_person(p_id, p_admin);
BEGIN
    IF who IS NULL THEN RETURN false; END IF;
    INSERT INTO cycle_audit (cycle_id, action, actor, detail, at)
        VALUES (NULL, 'act_as_request', lower(p_admin), left('як ' || who, 200), date_trunc('hour', now()));
    RETURN true;
END $$;

REVOKE ALL ON FUNCTION act_as_possible(), act_as_person(uuid, text), act_as_stop(uuid), act_as_start(text, text, int),
    act_as_request(uuid, text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION act_as_possible(), act_as_person(uuid, text), act_as_stop(uuid), act_as_start(text, text, int),
    act_as_request(uuid, text) TO surveys_web;

-- 3. ------------------------------------------------------------------------------------------------------------------
CREATE FUNCTION act_as_refuse() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION 'not possible while acting as another person (%)', TG_TABLE_NAME;
END $$;
REVOKE ALL ON FUNCTION act_as_refuse() FROM PUBLIC;
CREATE TRIGGER act_as_refuse BEFORE INSERT OR UPDATE OR DELETE ON holder_key FOR EACH ROW
    WHEN (coalesce(current_setting('surveys.act_as', true), '') <> '') EXECUTE FUNCTION act_as_refuse();
CREATE TRIGGER act_as_refuse BEFORE INSERT ON cycle_code_announced FOR EACH ROW
    WHEN (coalesce(current_setting('surveys.act_as', true), '') <> '') EXECUTE FUNCTION act_as_refuse();
CREATE TRIGGER act_as_refuse BEFORE INSERT ON directory_signin FOR EACH ROW
    WHEN (coalesce(current_setting('surveys.act_as', true), '') <> '') EXECUTE FUNCTION act_as_refuse();
CREATE TRIGGER act_as_refuse BEFORE INSERT OR UPDATE OR DELETE ON directory_grant FOR EACH ROW
    WHEN (coalesce(current_setting('surveys.act_as', true), '') <> '') EXECUTE FUNCTION act_as_refuse();
CREATE TRIGGER act_as_refuse BEFORE INSERT OR UPDATE ON report_access_override FOR EACH ROW
    WHEN (coalesce(current_setting('surveys.act_as', true), '') <> '') EXECUTE FUNCTION act_as_refuse();
CREATE TRIGGER act_as_refuse BEFORE INSERT OR UPDATE OR DELETE ON manager_correction FOR EACH ROW
    WHEN (coalesce(current_setting('surveys.act_as', true), '') <> '') EXECUTE FUNCTION act_as_refuse();
CREATE TRIGGER act_as_refuse BEFORE INSERT OR UPDATE OR DELETE ON manual_person FOR EACH ROW
    WHEN (coalesce(current_setting('surveys.act_as', true), '') <> '') EXECUTE FUNCTION act_as_refuse();
CREATE TRIGGER act_as_refuse BEFORE INSERT OR UPDATE ON assistant_connection FOR EACH ROW
    WHEN (coalesce(current_setting('surveys.act_as', true), '') <> '') EXECUTE FUNCTION act_as_refuse();
CREATE TRIGGER act_as_refuse BEFORE INSERT ON notify_request FOR EACH ROW
    WHEN (coalesce(current_setting('surveys.act_as', true), '') <> '') EXECUTE FUNCTION act_as_refuse();
CREATE TRIGGER act_as_refuse BEFORE INSERT ON notify_close_request FOR EACH ROW
    WHEN (coalesce(current_setting('surveys.act_as', true), '') <> '') EXECUTE FUNCTION act_as_refuse();

-- Who sees the reports (0191, 0192) is a matter of rights too. Not on DELETE: deleting a draft takes its rows along.
-- `cycle_protected_person` has no such lock: the launch, which is allowed while acting, fills it.
CREATE TRIGGER act_as_refuse BEFORE INSERT OR UPDATE ON cycle_hr_viewer FOR EACH ROW
    WHEN (coalesce(current_setting('surveys.act_as', true), '') <> '') EXECUTE FUNCTION act_as_refuse();
CREATE TRIGGER act_as_refuse BEFORE INSERT OR UPDATE ON report_recipient_named FOR EACH ROW
    WHEN (coalesce(current_setting('surveys.act_as', true), '') <> '') EXECUTE FUNCTION act_as_refuse();
CREATE TRIGGER cycle_z_act_as_access BEFORE UPDATE OF access_confirmed_by, access_confirmed_at ON cycle FOR EACH ROW
    WHEN (coalesce(current_setting('surveys.act_as', true), '') <> '' AND NEW.access_confirmed_at IS NOT NULL)
    EXECUTE FUNCTION act_as_refuse();

-- So is who administers a cycle (0207): adding, removing and taking over each write such a row. The creator of a cycle
-- that is made while acting is written without one.
CREATE TRIGGER act_as_refuse BEFORE INSERT ON cycle_change FOR EACH ROW
    WHEN (coalesce(current_setting('surveys.act_as', true), '') <> '' AND NEW.action IN ('admin_add', 'admin_remove', 'admin_take'))
    EXECUTE FUNCTION act_as_refuse();

-- A share is confirmed by a person, except where the system holds the keys (0057): that is the admin's own button.
CREATE FUNCTION act_as_no_share() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER
    SET search_path = pg_catalog, public, pg_temp AS $$
BEGIN
    PERFORM 1 FROM unlock_window w JOIN cycle c ON c.id = w.cycle_id WHERE w.id = NEW.window_id AND c.test_keys;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'not possible while acting as another person (unlock_share)';
    END IF;
    RETURN NEW;
END $$;
REVOKE ALL ON FUNCTION act_as_no_share() FROM PUBLIC;
CREATE TRIGGER act_as_refuse BEFORE INSERT ON unlock_share FOR EACH ROW
    WHEN (coalesce(current_setting('surveys.act_as', true), '') <> '') EXECUTE FUNCTION act_as_no_share();

-- The permanent mark of a cycle: an answer permit was taken in it while acting. Written only here; goes with the cycle.
CREATE TABLE cycle_acted (
    cycle_id uuid PRIMARY KEY REFERENCES cycle (id) ON DELETE CASCADE
);
GRANT SELECT ON cycle_acted TO surveys_web;

CREATE FUNCTION act_as_mark_cycle() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER
    SET search_path = pg_catalog, public, pg_temp AS $$
BEGIN
    PERFORM 1 FROM act_as_session s WHERE s.id::text = current_setting('surveys.act_as', true)
        AND s.stopped_at IS NULL AND s.expires_at > now();
    IF NOT FOUND OR NOT act_as_possible() THEN
        RAISE EXCEPTION 'this acting has ended';
    END IF;
    INSERT INTO cycle_acted (cycle_id) VALUES (NEW.cycle_id) ON CONFLICT DO NOTHING;
    RETURN NULL;
END $$;
REVOKE ALL ON FUNCTION act_as_mark_cycle() FROM PUBLIC;
CREATE TRIGGER act_as_mark_cycle AFTER INSERT ON issuance FOR EACH ROW
    WHEN (coalesce(current_setting('surveys.act_as', true), '') <> '') EXECUTE FUNCTION act_as_mark_cycle();
CREATE TRIGGER act_as_mark_cycle AFTER INSERT ON pulse_issuance FOR EACH ROW
    WHEN (coalesce(current_setting('surveys.act_as', true), '') <> '') EXECUTE FUNCTION act_as_mark_cycle();
