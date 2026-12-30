-- Migration 0334 (the protected store of a pilot comparison). No BEGIN/COMMIT (the applier wraps the file).
--
-- `comparison_item` holds the originals and the AI versions of one cycle, each sealed (core/comparison.py). A row has
-- a random id and the cycle: no author, person, group, question, score, time or order, and nothing that pairs an
-- original with its summary. Which of the two a text is, is inside the sealed value.
--
-- The job only inserts. The web role has no right on the texts or the keys: it reads through comparison_open, which
-- checks the list of readers and writes down every opening. As everywhere in this schema the functions trust the actor
-- address the web process gives.
CREATE TABLE comparison_key (
    cycle_id uuid PRIMARY KEY REFERENCES cycle ON DELETE CASCADE,
    kid      text NOT NULL,
    wrapped  bytea NOT NULL
);
CREATE TABLE comparison_item (
    id       uuid PRIMARY KEY,
    cycle_id uuid NOT NULL REFERENCES cycle ON DELETE CASCADE,
    sealed   jsonb NOT NULL
);
CREATE TABLE comparison_rating (
    item_id    uuid NOT NULL REFERENCES comparison_item ON DELETE CASCADE,
    reader     text NOT NULL,  -- person_key
    meaning    boolean NOT NULL,
    recognised boolean NOT NULL,
    PRIMARY KEY (item_id, reader)
);
-- What stays after the texts are deleted.
CREATE TABLE comparison_total (
    cycle_id   uuid NOT NULL REFERENCES cycle ON DELETE CASCADE,
    kind       text NOT NULL CHECK (kind IN ('original', 'ai')),
    rated      integer NOT NULL DEFAULT 0,
    meaning    integer NOT NULL DEFAULT 0,
    recognised integer NOT NULL DEFAULT 0,
    PRIMARY KEY (cycle_id, kind)
);
-- Who took part in a pilot cycle, as addresses and person keys: kept apart from `participant`, whose rows go with their
-- retention period, so that a respondent or a person reviewed can never be given the originals later.
CREATE TABLE comparison_bar (
    cycle_id uuid NOT NULL REFERENCES cycle ON DELETE CASCADE,
    who      text NOT NULL,
    PRIMARY KEY (cycle_id, who)
);
CREATE TABLE comparison_reader (
    cycle_id   uuid NOT NULL REFERENCES cycle ON DELETE CASCADE,
    person_key text NOT NULL,
    email      text NOT NULL,
    added_by   text NOT NULL,
    PRIMARY KEY (cycle_id, person_key)
);
CREATE TABLE comparison_log (
    id       bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    cycle_id uuid NOT NULL REFERENCES cycle ON DELETE CASCADE,
    action   text NOT NULL CHECK (action IN ('open', 'add', 'remove', 'delete')),
    actor    text NOT NULL,
    target   text,
    at       timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE comparison_deleted (
    cycle_id uuid PRIMARY KEY REFERENCES cycle ON DELETE CASCADE,
    at       timestamptz NOT NULL DEFAULT now()
);
GRANT INSERT ON comparison_key, comparison_item TO surveys_aggregate;

-- The security owner: the right of 0325, never beside the rights of an administrator or HR.
CREATE FUNCTION comparison_owner(p_actor text) RETURNS boolean
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp AS $$
    SELECT rule_person(p_actor, 'surveys_security') IS NOT NULL AND rule_person(p_actor, 'surveys_admin') IS NULL
       AND rule_person(p_actor, 'surveys_hr') IS NULL
$$;

CREATE FUNCTION comparison_bar_add(p_cycle uuid, p_emails text[]) RETURNS void
LANGUAGE sql SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp AS $$
    INSERT INTO comparison_bar (cycle_id, who)
        SELECT p_cycle, lower(e) FROM unnest(p_emails) e
        UNION SELECT p_cycle, d.person_key FROM unnest(p_emails) e
                JOIN directory d ON lower(d.work_email) = lower(e) AND d.person_key IS NOT NULL
        ON CONFLICT DO NOTHING
$$;

CREATE FUNCTION comparison_bar_row() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp AS $$
BEGIN
    IF EXISTS (SELECT 1 FROM cycle c WHERE c.id = NEW.cycle_id AND c.status <> 'draft' AND c.originals_until IS NOT NULL) THEN
        PERFORM comparison_bar_add(NEW.cycle_id, ARRAY[NEW.reviewee, NEW.reviewer]);
    END IF;
    RETURN NULL;
END $$;
CREATE TRIGGER comparison_bar_row AFTER INSERT OR UPDATE OF reviewee, reviewer ON participant
    FOR EACH ROW EXECUTE FUNCTION comparison_bar_row();

CREATE FUNCTION comparison_bar_launch() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp AS $$
BEGIN
    PERFORM comparison_bar_add(NEW.id, ARRAY[p.reviewee, p.reviewer]) FROM participant p WHERE p.cycle_id = NEW.id;
    RETURN NULL;
END $$;
CREATE TRIGGER comparison_bar_launch AFTER UPDATE OF status ON cycle FOR EACH ROW
    WHEN (OLD.status = 'draft' AND NEW.status <> 'draft' AND NEW.originals_until IS NOT NULL)
    EXECUTE FUNCTION comparison_bar_launch();

-- Somebody who may not read the originals of this cycle whatever the list says: an administrator, anybody with the HR
-- right, anybody who was a respondent, a person reviewed or their manager in it (`comparison_bar`).
CREATE FUNCTION comparison_barred(p_email text, p_cycle uuid) RETURNS boolean
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp AS $$
    SELECT rule_person(p_email, 'surveys_admin') IS NOT NULL OR administers(p_email, p_cycle)
        OR EXISTS (SELECT 1 FROM directory_grant g WHERE g.scope = 'surveys_hr' AND (lower(g.email) = lower(p_email)
              OR g.person_key IN (SELECT me.person_key FROM directory me WHERE lower(me.work_email) = lower(p_email))))
        OR EXISTS (SELECT 1 FROM comparison_bar b WHERE b.cycle_id = p_cycle AND (b.who = lower(p_email)
              OR b.who IN (SELECT me.person_key FROM directory me WHERE lower(me.work_email) = lower(p_email))))
$$;

-- The person_key of a reader who may read now, or NULL.
CREATE FUNCTION comparison_person(p_actor text, p_cycle uuid) RETURNS text
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp AS $$
    SELECT r.person_key FROM comparison_reader r
      JOIN directory d ON d.person_key = r.person_key AND lower(d.work_email) = lower(p_actor)
      JOIN cycle c ON c.id = r.cycle_id
     WHERE r.cycle_id = p_cycle AND c.originals_until >= current_date
       AND NOT EXISTS (SELECT 1 FROM comparison_deleted x WHERE x.cycle_id = c.id)
       AND NOT comparison_barred(p_actor, c.id)
     LIMIT 1
$$;

CREATE FUNCTION comparison_cycles(p_actor text)
RETURNS TABLE (cycle_id uuid, name text, until date, deleted boolean, may_read boolean)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp AS $$
    SELECT c.id, c.name, c.originals_until, EXISTS (SELECT 1 FROM comparison_deleted x WHERE x.cycle_id = c.id),
           comparison_person(p_actor, c.id) IS NOT NULL
      FROM cycle c
     WHERE c.originals_until IS NOT NULL AND c.status <> 'draft'
       AND (comparison_owner(p_actor) OR comparison_person(p_actor, c.id) IS NOT NULL)
     ORDER BY c.launched_at DESC NULLS LAST, c.id
$$;

-- One opening of the list: written down, then the sealed texts with this reader's own marks.
CREATE FUNCTION comparison_open(p_actor text, p_cycle uuid)
RETURNS TABLE (id uuid, sealed jsonb, meaning boolean, recognised boolean)
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp AS $$
#variable_conflict use_column
DECLARE
    who text := comparison_person(p_actor, p_cycle);
BEGIN
    IF who IS NULL THEN
        RAISE EXCEPTION 'not a reader of this comparison' USING ERRCODE = '42501';
    END IF;
    INSERT INTO comparison_log (cycle_id, action, actor) VALUES (p_cycle, 'open', p_actor);
    RETURN QUERY SELECT i.id, i.sealed, r.meaning, r.recognised FROM comparison_item i
        LEFT JOIN comparison_rating r ON r.item_id = i.id AND r.reader = who WHERE i.cycle_id = p_cycle;
END $$;

CREATE FUNCTION comparison_key_of(p_actor text, p_cycle uuid) RETURNS TABLE (kid text, wrapped bytea)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp AS $$
    SELECT k.kid, k.wrapped FROM comparison_key k
     WHERE k.cycle_id = p_cycle AND comparison_person(p_actor, p_cycle) IS NOT NULL
$$;

-- One mark per reader and text, never changed (the reader learns which kind it was once it is given).
CREATE FUNCTION comparison_rate(p_actor text, p_cycle uuid, p_item uuid, p_kind text, p_meaning boolean,
                                p_recognised boolean) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp AS $$
DECLARE
    who text := comparison_person(p_actor, p_cycle);
    n   integer;
BEGIN
    IF who IS NULL OR NOT EXISTS (SELECT 1 FROM comparison_item WHERE id = p_item AND cycle_id = p_cycle) THEN
        RAISE EXCEPTION 'not a reader of this comparison' USING ERRCODE = '42501';
    END IF;
    INSERT INTO comparison_rating (item_id, reader, meaning, recognised)
        VALUES (p_item, who, p_meaning, p_recognised) ON CONFLICT DO NOTHING;
    GET DIAGNOSTICS n = ROW_COUNT;
    IF n = 1 THEN
        INSERT INTO comparison_total AS t (cycle_id, kind, rated, meaning, recognised)
            VALUES (p_cycle, p_kind, 1, p_meaning::integer, p_recognised::integer)
            ON CONFLICT (cycle_id, kind) DO UPDATE SET rated = t.rated + 1, meaning = t.meaning + EXCLUDED.meaning,
                recognised = t.recognised + EXCLUDED.recognised;
    END IF;
END $$;

CREATE FUNCTION comparison_totals(p_actor text, p_cycle uuid)
RETURNS TABLE (kind text, rated integer, meaning integer, recognised integer)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp AS $$
    SELECT t.kind, t.rated, t.meaning, t.recognised FROM comparison_total t
     WHERE t.cycle_id = p_cycle AND comparison_owner(p_actor) ORDER BY t.kind
$$;

CREATE FUNCTION comparison_readers(p_actor text, p_cycle uuid) RETURNS TABLE (person_key text, email text)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp AS $$
    SELECT r.person_key, r.email FROM comparison_reader r
     WHERE r.cycle_id = p_cycle AND comparison_owner(p_actor) ORDER BY r.email
$$;

-- 'added' | 'unknown' (no such person) | 'barred' (see comparison_barred) | 'over'.
CREATE FUNCTION comparison_reader_add(p_actor text, p_cycle uuid, p_email text) RETURNS text
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp AS $$
DECLARE
    who text;
BEGIN
    IF NOT comparison_owner(p_actor) THEN
        RAISE EXCEPTION 'only the security owner names the readers' USING ERRCODE = '42501';
    END IF;
    IF NOT EXISTS (SELECT 1 FROM cycle c WHERE c.id = p_cycle AND c.status <> 'draft'
                    AND c.originals_until >= current_date)
       OR EXISTS (SELECT 1 FROM comparison_deleted WHERE cycle_id = p_cycle) THEN
        RETURN 'over';
    END IF;
    SELECT d.person_key INTO who FROM directory d WHERE lower(d.work_email) = lower(p_email) LIMIT 1;
    IF who IS NULL THEN
        RETURN 'unknown';
    END IF;
    IF comparison_barred(p_email, p_cycle) THEN
        RETURN 'barred';
    END IF;
    INSERT INTO comparison_reader (cycle_id, person_key, email, added_by)
        VALUES (p_cycle, who, lower(p_email), p_actor) ON CONFLICT DO NOTHING;
    INSERT INTO comparison_log (cycle_id, action, actor, target) VALUES (p_cycle, 'add', p_actor, lower(p_email));
    RETURN 'added';
END $$;

CREATE FUNCTION comparison_reader_remove(p_actor text, p_cycle uuid, p_person text) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp AS $$
BEGIN
    IF NOT comparison_owner(p_actor) THEN
        RAISE EXCEPTION 'only the security owner names the readers' USING ERRCODE = '42501';
    END IF;
    INSERT INTO comparison_log (cycle_id, action, actor, target)
        SELECT r.cycle_id, 'remove', p_actor, r.email FROM comparison_reader r
         WHERE r.cycle_id = p_cycle AND r.person_key = p_person;
    DELETE FROM comparison_reader WHERE cycle_id = p_cycle AND person_key = p_person;
END $$;

-- Everything but the totals and the record of who opened.
CREATE FUNCTION comparison_erase(p_cycle uuid) RETURNS void
LANGUAGE sql SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp AS $$
    DELETE FROM comparison_item WHERE cycle_id = p_cycle;
    DELETE FROM comparison_key WHERE cycle_id = p_cycle;
    DELETE FROM comparison_reader WHERE cycle_id = p_cycle;
    DELETE FROM comparison_bar WHERE cycle_id = p_cycle;
    INSERT INTO comparison_deleted (cycle_id) VALUES (p_cycle) ON CONFLICT DO NOTHING;
$$;

CREATE FUNCTION comparison_delete(p_actor text, p_cycle uuid) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp AS $$
BEGIN
    IF NOT comparison_owner(p_actor) THEN
        RAISE EXCEPTION 'only the security owner deletes the originals' USING ERRCODE = '42501';
    END IF;
    IF NOT EXISTS (SELECT 1 FROM cycle c WHERE c.id = p_cycle AND c.status <> 'draft'
                    AND c.originals_until IS NOT NULL) THEN
        RETURN;
    END IF;
    PERFORM comparison_erase(p_cycle);
    INSERT INTO comparison_log (cycle_id, action, actor) VALUES (p_cycle, 'delete', p_actor);
END $$;

-- The retention job: every cycle whose date has passed. Cycle ids only, so no number of texts is readable.
CREATE FUNCTION comparison_purge() RETURNS SETOF uuid
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp AS $$
DECLARE
    one uuid;
BEGIN
    FOR one IN SELECT c.id FROM cycle c WHERE c.originals_until < current_date
                  AND NOT EXISTS (SELECT 1 FROM comparison_deleted x WHERE x.cycle_id = c.id) LOOP
        PERFORM comparison_erase(one);
        RETURN NEXT one;
    END LOOP;
END $$;

-- Whether the job may still store originals for this cycle.
CREATE FUNCTION comparison_open_for_storing(p_cycle uuid) RETURNS boolean
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp AS $$
    SELECT COALESCE((SELECT n.kept_until >= current_date FROM comment_notice(p_cycle) n), false)
       AND NOT EXISTS (SELECT 1 FROM comparison_deleted WHERE cycle_id = p_cycle)
$$;

REVOKE ALL ON FUNCTION comparison_owner(text), comparison_barred(text, uuid), comparison_person(text, uuid),
    comparison_cycles(text), comparison_open(text, uuid), comparison_key_of(text, uuid),
    comparison_rate(text, uuid, uuid, text, boolean, boolean), comparison_totals(text, uuid),
    comparison_readers(text, uuid), comparison_reader_add(text, uuid, text),
    comparison_reader_remove(text, uuid, text), comparison_erase(uuid), comparison_delete(text, uuid),
    comparison_purge(), comparison_open_for_storing(uuid), comparison_bar_add(uuid, text[]), comparison_bar_row(),
    comparison_bar_launch() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION comparison_cycles(text), comparison_open(text, uuid), comparison_key_of(text, uuid),
    comparison_rate(text, uuid, uuid, text, boolean, boolean), comparison_totals(text, uuid),
    comparison_readers(text, uuid), comparison_reader_add(text, uuid, text),
    comparison_reader_remove(text, uuid, text), comparison_delete(text, uuid) TO surveys_web;
GRANT EXECUTE ON FUNCTION comparison_purge() TO surveys_retention;
GRANT EXECUTE ON FUNCTION comparison_open_for_storing(uuid) TO surveys_aggregate;
