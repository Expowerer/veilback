-- Migration 0325 (anonymity rule switches and their lock). No BEGIN/COMMIT (the applier wraps the file).
--
-- The registry of switches is veilback/core/rule_switches.py; the rows here mirror its codes, rule versions and whether
-- the feature is built, so that the database can refuse by itself. A feature that is built gets its own one-line
-- migration (`UPDATE rule_switch SET built = true WHERE code = '...'`); a changed rule text raises `version` the same
-- way, and then an earlier confirmation no longer counts.
--
-- The web role only reads these tables: it writes through rule_switch_set and rule_switch_confirm. As everywhere in
-- this schema the functions trust the actor address the web process gives.
CREATE TABLE rule_switch (
    code          text PRIMARY KEY,
    version       integer NOT NULL DEFAULT 1 CHECK (version > 0),
    built         boolean NOT NULL DEFAULT false,
    is_on         boolean NOT NULL DEFAULT false,
    turned_on_by  text,  -- person_key
    CHECK (built OR NOT is_on)
);
INSERT INTO rule_switch (code) VALUES
    ('small_groups'), ('form_changes'), ('files_within_rights'), ('hr_full_report'), ('comments_summary'), ('comments_written');

CREATE TABLE rule_switch_log (
    id         bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    code       text NOT NULL REFERENCES rule_switch,
    version    integer NOT NULL,
    action     text NOT NULL CHECK (action IN ('on', 'off', 'confirm', 'refuse')),
    actor      text NOT NULL,
    person_key text NOT NULL,
    at         timestamptz NOT NULL DEFAULT now()
);
GRANT SELECT ON rule_switch, rule_switch_log TO surveys_web;

CREATE FUNCTION rule_switch_log_keep() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION 'rule_switch_log is append-only';
END $$;
CREATE TRIGGER rule_switch_log_keep BEFORE UPDATE OR DELETE ON rule_switch_log
    FOR EACH ROW EXECUTE FUNCTION rule_switch_log_keep();
CREATE TRIGGER rule_switch_log_keep_all BEFORE TRUNCATE ON rule_switch_log
    FOR EACH STATEMENT EXECUTE FUNCTION rule_switch_log_keep();

-- The person at this address if they hold this right now (a grant counts only for the person it was issued to).
CREATE FUNCTION rule_person(p_actor text, p_scope text) RETURNS text
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp AS $$
    SELECT d.person_key FROM directory d JOIN directory_grant g ON g.person_key = d.person_key
     WHERE lower(d.work_email) = lower(p_actor) AND g.scope = p_scope LIMIT 1
$$;

-- The system administrator turns a switch on or off. true = changed (and logged); false = it already was so.
CREATE FUNCTION rule_switch_set(p_actor text, p_code text, p_on boolean) RETURNS boolean
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp AS $$
DECLARE
    who text := rule_person(p_actor, 'surveys_admin');
    s   rule_switch%ROWTYPE;
BEGIN
    IF who IS NULL OR rule_person(p_actor, 'surveys_scores') IS NULL THEN
        RAISE EXCEPTION 'only the system administrator changes a rule switch' USING ERRCODE = '42501';
    END IF;
    SELECT * INTO s FROM rule_switch WHERE code = p_code FOR UPDATE;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'no such rule switch';
    END IF;
    IF s.is_on = p_on THEN
        RETURN false;
    END IF;
    IF p_on AND NOT s.built THEN
        RAISE EXCEPTION 'this rule is not ready yet' USING ERRCODE = 'SV325';
    END IF;
    UPDATE rule_switch SET is_on = p_on, turned_on_by = CASE WHEN p_on THEN who END WHERE code = p_code;
    INSERT INTO rule_switch_log (code, version, action, actor, person_key)
        VALUES (p_code, s.version, CASE WHEN p_on THEN 'on' ELSE 'off' END, p_actor, who);
    RETURN true;
END $$;

-- The security owner confirms (or refuses) a switch that is on, for real cycles. Never the person who turned it on,
-- and never somebody who administers or runs HR here. p_version = the rule text they read.
CREATE FUNCTION rule_switch_confirm(p_actor text, p_code text, p_version integer, p_yes boolean) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp AS $$
DECLARE
    who text := rule_person(p_actor, 'surveys_security');
    s   rule_switch%ROWTYPE;
BEGIN
    IF who IS NULL OR rule_person(p_actor, 'surveys_admin') IS NOT NULL OR rule_person(p_actor, 'surveys_hr') IS NOT NULL THEN
        RAISE EXCEPTION 'only the security owner confirms a rule' USING ERRCODE = '42501';
    END IF;
    SELECT * INTO s FROM rule_switch WHERE code = p_code FOR UPDATE;
    IF NOT FOUND OR NOT s.is_on OR s.version IS DISTINCT FROM p_version THEN
        RAISE EXCEPTION 'the rule has changed, read it again' USING ERRCODE = 'SV325';
    END IF;
    IF s.turned_on_by = who THEN
        RAISE EXCEPTION 'the person who turned a rule on cannot confirm it' USING ERRCODE = '42501';
    END IF;
    INSERT INTO rule_switch_log (code, version, action, actor, person_key)
        VALUES (p_code, s.version, CASE WHEN p_yes THEN 'confirm' ELSE 'refuse' END, p_actor, who);
END $$;

-- The log row that confirms a switch as it is now, or NULL: the latest answer since it was last turned on, for the
-- current rule text, a yes, by somebody else.
CREATE FUNCTION rule_confirmation(p_code text) RETURNS bigint
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp AS $$
    SELECT l.id
      FROM rule_switch s
      CROSS JOIN LATERAL (
          SELECT a.id, a.action, a.version, a.person_key FROM rule_switch_log a
           WHERE a.code = s.code AND a.action IN ('confirm', 'refuse')
             AND a.id > COALESCE((SELECT max(o.id) FROM rule_switch_log o WHERE o.code = s.code AND o.action = 'on'), 0)
           ORDER BY a.id DESC LIMIT 1) l
     WHERE s.code = p_code AND s.is_on AND l.action = 'confirm' AND l.version = s.version
       AND l.person_key IS DISTINCT FROM s.turned_on_by
$$;

-- What a cycle was launched with. Written once, by the trigger below; nothing changes it afterwards.
CREATE TABLE cycle_rule (
    cycle_id        uuid NOT NULL REFERENCES cycle ON DELETE CASCADE,
    code            text NOT NULL REFERENCES rule_switch,
    version         integer NOT NULL,
    is_on           boolean NOT NULL,
    confirmation_id bigint REFERENCES rule_switch_log,
    PRIMARY KEY (cycle_id, code)
);
GRANT SELECT ON cycle_rule TO surveys_web;

CREATE FUNCTION cycle_rule_keep() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    -- the one way out: the cycle itself is deleted (delete_finished_cycle and the removal of a trial hold the ticket of
    -- 0142; a cascade runs after the row of the cycle is gone)
    IF TG_OP = 'DELETE' THEN
        IF cycle_delete_open(OLD.cycle_id) OR NOT EXISTS (SELECT 1 FROM cycle WHERE id = OLD.cycle_id) THEN
            RETURN OLD;
        END IF;
    END IF;
    RAISE EXCEPTION 'the rules of a launched cycle do not change';
END $$;
CREATE TRIGGER cycle_rule_keep BEFORE UPDATE OR DELETE ON cycle_rule
    FOR EACH ROW EXECUTE FUNCTION cycle_rule_keep();

CREATE FUNCTION cycle_rule_freeze() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER
    SET search_path = pg_catalog, public, pg_temp AS $$
BEGIN
    INSERT INTO cycle_rule (cycle_id, code, version, is_on, confirmation_id)
        SELECT NEW.id, s.code, s.version, s.is_on, rule_confirmation(s.code) FROM rule_switch s
        ON CONFLICT DO NOTHING;
    RETURN NULL;
END $$;
REVOKE ALL ON FUNCTION cycle_rule_freeze() FROM PUBLIC;
CREATE TRIGGER cycle_rule_freeze AFTER UPDATE OF status ON cycle FOR EACH ROW
    WHEN (NEW.kind = '360' AND OLD.status = 'draft' AND NEW.status = 'launched') EXECUTE FUNCTION cycle_rule_freeze();
CREATE TRIGGER cycle_rule_freeze_insert AFTER INSERT ON cycle FOR EACH ROW
    WHEN (NEW.kind = '360' AND NEW.status = 'launched') EXECUTE FUNCTION cycle_rule_freeze();

-- The one question features ask. A draft: what is on now. A launched cycle: what was frozen into it (none before 0325).
CREATE FUNCTION rule_on(p_cycle uuid, p_code text) RETURNS boolean
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp AS $$
    SELECT COALESCE((SELECT CASE WHEN c.status = 'draft'
                                 THEN (SELECT s.is_on FROM rule_switch s WHERE s.code = p_code)
                                 ELSE (SELECT r.is_on FROM cycle_rule r WHERE r.cycle_id = c.id AND r.code = p_code) END
                       FROM cycle c WHERE c.id = p_cycle), false)
$$;

REVOKE ALL ON FUNCTION rule_person(text, text), rule_switch_set(text, text, boolean),
    rule_switch_confirm(text, text, integer, boolean), rule_confirmation(text), rule_on(uuid, text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION rule_switch_set(text, text, boolean), rule_switch_confirm(text, text, integer, boolean),
    rule_confirmation(text), rule_on(uuid, text) TO surveys_web;
GRANT EXECUTE ON FUNCTION rule_on(uuid, text) TO surveys_aggregate;

-- The launch check of a real cycle: no rule on without a valid confirmation, and at most one key holder from HR.
DO $$
DECLARE
    def text;
    newdef text;
BEGIN
    SELECT pg_get_functiondef('real_run_launch_check()'::regprocedure) INTO def;
    newdef := replace(def, 'WHEN c.ai_paraphrase THEN ''outside_ai''',
        'WHEN c.ai_paraphrase THEN ''outside_ai''' || chr(10)
        || '        WHEN EXISTS (SELECT 1 FROM cycle_rule r WHERE r.cycle_id = c.id AND r.is_on AND r.confirmation_id IS NULL) THEN ''rules''' || chr(10)
        || '        WHEN (SELECT count(*) FROM cycle_holder h WHERE h.cycle_id = c.id AND EXISTS (SELECT 1 FROM directory_grant g' || chr(10)
        || '                 WHERE g.scope = ''surveys_hr'' AND (g.person_key = h.person_key OR lower(g.email) = h.email))) > 1 THEN ''holder_hr''');
    IF newdef = def THEN
        RAISE EXCEPTION 'real_run_launch_check has an unexpected shape';
    END IF;
    EXECUTE newdef;
END $$;
