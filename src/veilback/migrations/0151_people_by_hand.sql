-- Migration 0151 (people and managers corrected by hand; people who left). No BEGIN/COMMIT (the applier wraps the file).
--
-- `directory` is a copy that the sync replaces every time. What an admin changes by hand lives in tables of its own, and
-- the sync puts it on top of each new copy. Nothing here gives a right to sign in: `bind_identity` (0046) needs a row of
-- `person_source`, which only the sync writes, for a record of the source system.

-- 1. A lasting correction of somebody's manager. Both people are kept as persons, never as addresses.
CREATE TABLE manager_correction (
    person_key     text PRIMARY KEY,
    manager_key    text CHECK (manager_key <> person_key),  -- NULL = no manager
    source_manager text,                                    -- the address the source system gives, kept up to date by the sync
    set_by         text NOT NULL,
    set_at         timestamptz NOT NULL DEFAULT now()
);
GRANT SELECT ON manager_correction TO surveys_web, surveys_sync;
GRANT UPDATE (source_manager) ON manager_correction TO surveys_sync;

-- 2. A person added by hand. The row stays, with `joined_at`, once a record of the source system has the same address.
CREATE TABLE manual_person (
    person_key   text PRIMARY KEY CHECK (person_key LIKE 'hand:%'),
    work_email   text NOT NULL UNIQUE CHECK (work_email = lower(work_email)),
    display_name text NOT NULL CHECK (length(display_name) BETWEEN 1 AND 200),
    manager_key  text,
    added_by     text NOT NULL,
    added_at     timestamptz NOT NULL DEFAULT now(),
    joined_at    timestamptz
);
GRANT SELECT ON manual_person TO surveys_web, surveys_sync;
GRANT UPDATE (joined_at) ON manual_person TO surveys_sync;

-- An address the HR system gives to a record of another person (a former employee who came back, a used address): the two are
-- never joined by themselves; the mismatch list names the address until the entry made by hand is removed.
ALTER TABLE directory_mismatch DROP CONSTRAINT directory_mismatch_reason_check;
ALTER TABLE directory_mismatch ADD CONSTRAINT directory_mismatch_reason_check CHECK (reason IN (
    'never_signed_in', 'ambiguous_address', 'no_source_id', 'hand_conflict'));
ALTER TABLE directory_mismatch DROP CONSTRAINT directory_mismatch_pkey;
ALTER TABLE directory_mismatch ADD PRIMARY KEY (work_email, reason);

-- 3. People who left keep a record. Written by the sync, removed with the other data of people who left (retention).
CREATE TABLE directory_left (
    person_key   text PRIMARY KEY,
    work_email   text NOT NULL,
    display_name text NOT NULL,
    department   text,
    left_at      timestamptz NOT NULL DEFAULT now()
);
GRANT SELECT ON directory_left TO surveys_web;
GRANT SELECT, INSERT, UPDATE, DELETE ON directory_left TO surveys_sync;
GRANT SELECT (person_key, left_at), DELETE ON directory_left TO surveys_retention;
GRANT SELECT (person_key), DELETE ON manager_correction, manual_person TO surveys_retention;

-- The sync and the functions below never overlap: a change made while a copy is being replaced would be lost.
CREATE FUNCTION directory_change_lock() RETURNS void LANGUAGE sql
    SET search_path = pg_catalog, public, pg_temp AS $$ SELECT pg_advisory_xact_lock(hashtextextended('surveys directory', 0)) $$;
REVOKE ALL ON FUNCTION directory_change_lock() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION directory_change_lock() TO surveys_sync;

-- ok | person | manager | self | loop. `p_manager` '' or NULL = no manager.
CREATE FUNCTION correct_manager(p_person text, p_manager text, p_actor text) RETURNS text
    LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp AS $$
DECLARE
    who directory%ROWTYPE;
    boss directory%ROWTYPE;
    wanted text := lower(trim(coalesce(p_manager, '')));
BEGIN
    PERFORM directory_change_lock();
    SELECT * INTO who FROM directory d WHERE lower(d.work_email) = lower(trim(p_person)) AND d.person_key IS NOT NULL;
    IF NOT FOUND THEN
        RETURN 'person';
    END IF;
    IF wanted <> '' THEN
        SELECT * INTO boss FROM directory d WHERE lower(d.work_email) = wanted AND d.person_key IS NOT NULL;
        IF NOT FOUND THEN
            RETURN 'manager';
        END IF;
        IF boss.person_key = who.person_key THEN
            RETURN 'self';
        END IF;
        IF EXISTS (WITH RECURSIVE up (email) AS (
                       SELECT lower(boss.manager_email)
                       UNION SELECT lower(d.manager_email) FROM up JOIN directory d ON lower(d.work_email) = up.email)
                   SELECT 1 FROM up WHERE email = lower(who.work_email)) THEN
            RETURN 'loop';
        END IF;
    END IF;
    INSERT INTO manager_correction (person_key, manager_key, source_manager, set_by)
    VALUES (who.person_key, boss.person_key, lower(who.manager_email), lower(p_actor))
    ON CONFLICT (person_key) DO UPDATE
       SET manager_key = excluded.manager_key, set_by = excluded.set_by, set_at = now();
    UPDATE directory SET manager_email = lower(boss.work_email) WHERE person_key = who.person_key;
    INSERT INTO cycle_audit (cycle_id, action, actor, detail)
    VALUES (NULL, 'directory_change', lower(p_actor), left('manager corrected: ' || lower(who.work_email) || ' -> '
            || coalesce(lower(boss.work_email), 'none'), 200));
    RETURN 'ok';
END $$;

-- Back to what the source system says. false = there was no correction.
CREATE FUNCTION undo_manager_correction(p_person text, p_actor text) RETURNS boolean
    LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp AS $$
DECLARE
    gone manager_correction%ROWTYPE;
BEGIN
    PERFORM directory_change_lock();
    DELETE FROM manager_correction c USING directory d
     WHERE d.person_key = c.person_key AND lower(d.work_email) = lower(trim(p_person)) RETURNING c.* INTO gone;
    IF NOT FOUND THEN
        RETURN false;
    END IF;
    UPDATE directory SET manager_email = gone.source_manager WHERE person_key = gone.person_key;
    INSERT INTO cycle_audit (cycle_id, action, actor, detail)
    VALUES (NULL, 'directory_change', lower(p_actor), left('manager correction undone: ' || lower(trim(p_person)), 200));
    RETURN true;
END $$;

-- ok | address | domain | exists | guest | manager. A work address: its domain is one the directory already has. An
-- outside reviewer is invited into a cycle instead and is never a person of the directory (0069).
CREATE FUNCTION add_manual_person(p_email text, p_name text, p_manager text, p_actor text) RETURNS text
    LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp AS $$
DECLARE
    address text := lower(trim(p_email));
    shown text := left(coalesce(nullif(regexp_replace(trim(coalesce(p_name, '')), '\s+', ' ', 'g'), ''), split_part(address, '@', 1)), 200);
    boss directory%ROWTYPE;
    k text := 'hand:' || gen_random_uuid();
BEGIN
    PERFORM directory_change_lock();
    IF address IS NULL OR length(address) > 200 OR address !~ '^[^@\s,;<>"]+@[^@\s,;<>"]+\.[^@\s,;<>"]+$' THEN
        RETURN 'address';
    END IF;
    IF EXISTS (SELECT 1 FROM directory d WHERE lower(d.work_email) = address)
       OR EXISTS (SELECT 1 FROM manual_person m WHERE m.work_email = address AND m.joined_at IS NULL) THEN
        RETURN 'exists';
    END IF;
    IF NOT EXISTS (SELECT 1 FROM directory d WHERE split_part(lower(d.work_email), '@', 2) = split_part(address, '@', 2)
                      AND NOT EXISTS (SELECT 1 FROM manual_person m WHERE m.person_key = d.person_key AND m.joined_at IS NULL)) THEN
        RETURN 'domain';
    END IF;
    IF EXISTS (SELECT 1 FROM external_reviewer e WHERE e.email = address AND e.revoked_at IS NULL) THEN
        RETURN 'guest';
    END IF;
    IF trim(coalesce(p_manager, '')) <> '' THEN
        SELECT * INTO boss FROM directory d WHERE lower(d.work_email) = lower(trim(p_manager)) AND d.person_key IS NOT NULL;
        IF NOT FOUND THEN
            RETURN 'manager';
        END IF;
    END IF;
    DELETE FROM manual_person WHERE work_email = address;  -- joined once and gone since: a new person
    INSERT INTO manual_person (person_key, work_email, display_name, manager_key, added_by)
    VALUES (k, address, shown, boss.person_key, lower(p_actor));
    INSERT INTO directory (work_email, display_name, manager_email, person_key) VALUES (address, shown, lower(boss.work_email), k);
    INSERT INTO cycle_audit (cycle_id, action, actor, detail)
    VALUES (NULL, 'directory_change', lower(p_actor), left('person added by hand: ' || address, 200));
    RETURN 'ok';
END $$;

-- A mistaken entry goes away again while no cycle knows the person. ok | none | used. Where the address belongs to another
-- person's record by now, only the entry goes: that person's participation is not its business.
CREATE FUNCTION remove_manual_person(p_email text, p_actor text) RETURNS text
    LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp AS $$
DECLARE
    address text := lower(trim(p_email));
    k text;
BEGIN
    PERFORM directory_change_lock();
    SELECT m.person_key INTO k FROM manual_person m WHERE m.work_email = address AND m.joined_at IS NULL;
    IF k IS NULL THEN
        RETURN 'none';
    END IF;
    IF EXISTS (SELECT 1 FROM directory d WHERE d.person_key = k)
       AND (EXISTS (SELECT 1 FROM participant p WHERE lower(p.reviewee) = address OR lower(p.reviewer) = address)
            OR EXISTS (SELECT 1 FROM directory d WHERE lower(d.manager_email) = address)
            OR EXISTS (SELECT 1 FROM cycle c WHERE lower(c.peer_approver) = address AND c.status IN ('draft', 'launched'))) THEN
        RETURN 'used';
    END IF;
    DELETE FROM manager_correction WHERE person_key = k;
    DELETE FROM manual_person WHERE person_key = k;
    DELETE FROM directory WHERE person_key = k;
    DELETE FROM directory_mismatch WHERE work_email = address AND reason = 'hand_conflict';
    INSERT INTO cycle_audit (cycle_id, action, actor, detail)
    VALUES (NULL, 'directory_change', lower(p_actor), left('person added by hand removed: ' || address, 200));
    RETURN 'ok';
END $$;
REVOKE ALL ON FUNCTION correct_manager(text, text, text), undo_manager_correction(text, text),
    add_manual_person(text, text, text, text), remove_manual_person(text, text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION correct_manager(text, text, text), undo_manager_correction(text, text),
    add_manual_person(text, text, text, text), remove_manual_person(text, text) TO surveys_web;

-- 4. A correction never opens an earlier report. Published reports name their readers as persons (0046, 0104), and a cycle
--    launched since 0104 fixed them at its launch. What is left is an unpublished report of an older cycle, whose manager
--    is read at publication: there a correction made after that launch does not count.
CREATE FUNCTION report_default_manager(p_cycle uuid, p_reviewee text) RETURNS text
    LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp AS $$
    SELECT CASE WHEN x.person_key IS NULL THEN lower(d.manager_email) ELSE lower(x.source_manager) END
      FROM directory d LEFT JOIN manager_correction x ON x.person_key = d.person_key
           AND x.set_at > coalesce((SELECT c.launched_at FROM cycle c WHERE c.id = p_cycle), '-infinity')
     WHERE lower(d.work_email) = lower(p_reviewee) ORDER BY d.work_email LIMIT 1
$$;
REVOKE ALL ON FUNCTION report_default_manager(uuid, text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION report_default_manager(uuid, text) TO surveys_web;

CREATE OR REPLACE FUNCTION report_release_access() RETURNS trigger LANGUAGE plpgsql
    SET search_path = pg_catalog, public, pg_temp AS $$
BEGIN
    NEW.reviewee_left := NOT EXISTS (SELECT 1 FROM directory d WHERE lower(d.work_email) = lower(NEW.reviewee));
    IF NEW.reviewee_left THEN
        NEW.access_manager := NULL;
    ELSE
        NEW.access_manager := COALESCE(
            (SELECT o.manager_email FROM report_access_override o
              WHERE o.cycle_id = NEW.cycle_id AND lower(o.reviewee) = lower(NEW.reviewee)),
            report_default_manager(NEW.cycle_id, NEW.reviewee));
    END IF;
    RETURN NEW;
END $$;

-- 5. 'directory_change' joins the audit actions, and belongs to no cycle. Both lists are read live and extended.
DO $$
DECLARE
    what text;
    def text;
    newdef text;
BEGIN
    FOREACH what IN ARRAY ARRAY['cycle_audit_action_check', 'cycle_audit_cycle_or_view_as'] LOOP
        SELECT pg_get_constraintdef(oid) INTO def FROM pg_constraint
         WHERE conname = what AND conrelid = 'cycle_audit'::regclass;
        newdef := regexp_replace(def, '\](\)+)\s*$', ', ''directory_change''::text]\1');
        IF def IS NULL OR newdef = def THEN
            RAISE EXCEPTION '% has an unexpected shape: %', what, def;
        END IF;
        EXECUTE format('ALTER TABLE cycle_audit DROP CONSTRAINT %I', what);
        EXECUTE format('ALTER TABLE cycle_audit ADD CONSTRAINT %I ', what) || newdef;
    END LOOP;
END $$;
