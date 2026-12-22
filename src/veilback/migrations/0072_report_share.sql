-- Migration 0072: passing a published 360 report to another person in the portal. No BEGIN/COMMIT (the applier wraps
-- the file).
--
-- Default deny. The web role can write NOTHING here: it only calls three definer functions, which decide who may share
-- (the person the report is about, or their approved manager; level 'share' / 'full'), who may withdraw (the giver or
-- the person the report is about) and who may open (the recipient), and write the audit row in the same transaction.
-- One view, `report_share_live`, is the only definition of "this access still works".

CREATE TABLE report_share (
    id                  bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    cycle_id            uuid NOT NULL,
    reviewee            text NOT NULL,
    recipient_person    text NOT NULL,
    shared_by_person    text NOT NULL,
    relation            text NOT NULL CHECK (relation IN ('reviewee', 'manager')),
    created_at          timestamptz NOT NULL DEFAULT now(),
    expires_at          timestamptz NOT NULL DEFAULT now() + interval '90 days',
    withdrawn_at        timestamptz,
    withdrawn_by_person text,                -- NULL with withdrawn_at set: ended because the recipient left
    CHECK (expires_at <= created_at + interval '90 days'),
    CHECK (recipient_person <> shared_by_person),
    -- a purged report takes its shares with it (retention, class `reports`)
    FOREIGN KEY (cycle_id, reviewee) REFERENCES report (cycle_id, reviewee) ON DELETE CASCADE
);
CREATE INDEX report_share_report ON report_share (cycle_id, reviewee);
CREATE INDEX report_share_recipient ON report_share (recipient_person);

CREATE VIEW report_share_live AS
    SELECT s.id, s.cycle_id, s.reviewee, s.recipient_person, s.shared_by_person, s.relation, s.created_at, s.expires_at
      FROM report_share s
      JOIN report r ON r.cycle_id = s.cycle_id AND r.reviewee = s.reviewee
      JOIN cycle c ON c.id = r.cycle_id
     WHERE s.withdrawn_at IS NULL AND s.expires_at > now()
       AND r.released_at IS NOT NULL AND c.status IN ('closed', 'released') AND c.kind = '360'
       AND c.report_access_level IN ('share', 'full') AND NOT r.reviewee_left
       AND EXISTS (SELECT 1 FROM directory d WHERE d.person_key = r.reviewee_person)
       AND EXISTS (SELECT 1 FROM directory d WHERE d.person_key = s.recipient_person);
GRANT SELECT ON report_share_live TO surveys_web;

-- How the signed-in address may share this report: 'reviewee', 'manager' (the approved one, frozen at release) or NULL.
CREATE FUNCTION report_share_relation(p_actor text, p_cycle uuid, p_reviewee text) RETURNS text
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp AS $$
    SELECT CASE WHEN me.person_key = r.reviewee_person THEN 'reviewee'
                WHEN me.person_key = r.access_manager_person THEN 'manager' END
      FROM report r JOIN cycle c ON c.id = r.cycle_id
      JOIN directory me ON lower(me.work_email) = lower(p_actor)
     WHERE r.cycle_id = p_cycle AND lower(r.reviewee) = lower(p_reviewee)
       AND r.released_at IS NOT NULL AND c.status IN ('closed', 'released') AND c.kind = '360'
       AND c.report_access_level IN ('share', 'full') AND NOT r.reviewee_left
       AND EXISTS (SELECT 1 FROM directory d WHERE d.person_key = r.reviewee_person)
     LIMIT 1
$$;

-- 'ok' | 'refused' (no right) | 'recipient' (that person cannot receive it) | 'already' (this giver already did)
CREATE FUNCTION report_share_create(p_actor text, p_cycle uuid, p_reviewee text, p_recipient text) RETURNS text
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp AS $$
DECLARE
    rel text := report_share_relation(p_actor, p_cycle, p_reviewee);
    me text;
    them text;
    target report%ROWTYPE;
    new_id bigint;
BEGIN
    IF rel IS NULL THEN
        RETURN 'refused';
    END IF;
    SELECT * INTO target FROM report r WHERE r.cycle_id = p_cycle AND lower(r.reviewee) = lower(p_reviewee)
       FOR UPDATE;  -- two concurrent shares of one report run one after the other
    SELECT d.person_key INTO me FROM directory d WHERE lower(d.work_email) = lower(p_actor);
    SELECT d.person_key INTO them FROM directory d WHERE lower(d.work_email) = lower(p_recipient);
    IF them IS NULL OR them = me OR them = target.reviewee_person THEN
        RETURN 'recipient';
    END IF;
    IF EXISTS (SELECT 1 FROM report_share_live l WHERE l.cycle_id = p_cycle AND l.reviewee = target.reviewee
                  AND l.recipient_person = them AND l.shared_by_person = me) THEN
        RETURN 'already';
    END IF;
    INSERT INTO report_share (cycle_id, reviewee, recipient_person, shared_by_person, relation)
    VALUES (p_cycle, target.reviewee, them, me, rel) RETURNING id INTO new_id;
    INSERT INTO cycle_audit (cycle_id, action, actor, detail)
    VALUES (p_cycle, 'report_share', lower(p_actor), 'share #' || new_id);
    RETURN 'ok';
END $$;

-- The giver or the person the report is about. False = no such share, already ended, or not theirs.
CREATE FUNCTION report_share_withdraw(p_actor text, p_share bigint) RETURNS boolean
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp AS $$
DECLARE
    me text;
    cid uuid;
BEGIN
    SELECT d.person_key INTO me FROM directory d WHERE lower(d.work_email) = lower(p_actor);
    UPDATE report_share s SET withdrawn_at = now(), withdrawn_by_person = me
      FROM report r
     WHERE s.id = p_share AND s.withdrawn_at IS NULL AND r.cycle_id = s.cycle_id AND r.reviewee = s.reviewee
       AND (s.shared_by_person = me OR r.reviewee_person = me)
    RETURNING s.cycle_id INTO cid;
    IF cid IS NULL THEN
        RETURN false;
    END IF;
    INSERT INTO cycle_audit (cycle_id, action, actor, detail)
    VALUES (cid, 'report_share_withdraw', lower(p_actor), 'share #' || p_share);
    RETURN true;
END $$;

-- One view of a shared report: true and one audit row only for the recipient of a live share. `p_viewed_as` is set when
-- an admin looks through «Переглянути як»: the row then names the real person.
CREATE FUNCTION report_share_open(p_actor text, p_share bigint, p_viewed_as text) RETURNS boolean
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp AS $$
DECLARE
    cid uuid;
BEGIN
    SELECT l.cycle_id INTO cid FROM report_share_live l JOIN directory d ON d.person_key = l.recipient_person
     WHERE l.id = p_share AND lower(d.work_email) = lower(coalesce(p_viewed_as, p_actor));
    IF cid IS NULL THEN
        RETURN false;
    END IF;
    INSERT INTO cycle_audit (cycle_id, action, actor, detail)
    VALUES (cid, 'report_share_view', lower(p_actor),
            left('share #' || p_share || coalesce('; view-as ' || lower(p_viewed_as), ''), 200));
    RETURN true;
END $$;

REVOKE ALL ON FUNCTION report_share_relation(text, uuid, text) FROM PUBLIC;
REVOKE ALL ON FUNCTION report_share_create(text, uuid, text, text) FROM PUBLIC;
REVOKE ALL ON FUNCTION report_share_withdraw(text, bigint) FROM PUBLIC;
REVOKE ALL ON FUNCTION report_share_open(text, bigint, text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION report_share_relation(text, uuid, text), report_share_create(text, uuid, text, text),
    report_share_withdraw(text, bigint), report_share_open(text, bigint, text) TO surveys_web;

-- A recipient who leaves the directory loses the access for good (also if they come back). Checked at COMMIT, because
-- the directory sync deletes every row and inserts them again in one transaction.
CREATE FUNCTION report_share_recipient_left() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER
    SET search_path = pg_catalog, public, pg_temp AS $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM directory d WHERE d.person_key = OLD.person_key) THEN
        UPDATE report_share SET withdrawn_at = now() WHERE recipient_person = OLD.person_key AND withdrawn_at IS NULL;
    END IF;
    RETURN NULL;
END $$;
REVOKE ALL ON FUNCTION report_share_recipient_left() FROM PUBLIC;
CREATE CONSTRAINT TRIGGER report_share_recipient_left AFTER DELETE OR UPDATE ON directory
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW WHEN (OLD.person_key IS NOT NULL)
    EXECUTE FUNCTION report_share_recipient_left();

-- The reviewee is told by mail when the manager shares: the sender reads these columns only, never the recipient.
GRANT SELECT (cycle_id, reviewee, relation, created_at) ON report_share TO surveys_notify;

-- New audit actions and the new mail kind. Both lists are read from the live constraint and extended, so the order of
-- the lanes' migrations does not matter.
DO $$
DECLARE
    spec record;
    def text;
    newdef text;
BEGIN
    FOR spec IN SELECT * FROM (VALUES
        ('cycle_audit', 'cycle_audit_action_check',
         ', ''report_share''::text, ''report_share_view''::text, ''report_share_withdraw''::text'),
        ('notify_outbox', 'notify_outbox_kind_check', ', ''report_shared''::text')) AS t(tab, con, added)
    LOOP
        SELECT pg_get_constraintdef(oid) INTO def FROM pg_constraint
         WHERE conname = spec.con AND conrelid = spec.tab::regclass;
        newdef := regexp_replace(def, '\]\)\)\)\s*$', spec.added || '])))');
        IF def IS NULL OR newdef = def THEN
            RAISE EXCEPTION '% has an unexpected shape: %', spec.con, def;
        END IF;
        EXECUTE format('ALTER TABLE %I DROP CONSTRAINT %I', spec.tab, spec.con);
        EXECUTE format('ALTER TABLE %I ADD CONSTRAINT %I ', spec.tab, spec.con) || newdef;
    END LOOP;
END $$;
