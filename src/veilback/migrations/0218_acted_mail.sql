-- Migration 0218 (nothing done while acting sends a letter). No BEGIN/COMMIT (the applier wraps the file).
--
-- Most letters are not queued by the request: the sender derives them later from the state a step left behind. So a step
-- taken while acting (0216) writes which kinds of letter of that cycle are not sent; the sender asks before it queues.
-- The reminders of the daily run are not in the list: nobody started them by acting. What the request itself would queue
-- is dropped.

CREATE TABLE acted_mail (
    cycle_id uuid NOT NULL REFERENCES cycle (id) ON DELETE CASCADE,
    kind     text NOT NULL,
    PRIMARY KEY (cycle_id, kind)
);
GRANT SELECT ON acted_mail TO surveys_notify, surveys_web;

-- The arguments of the trigger are the kinds.
CREATE FUNCTION acted_mail_mark() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER
    SET search_path = pg_catalog, public, pg_temp AS $$
DECLARE
    cid uuid := (to_jsonb(NEW) ->> CASE WHEN TG_TABLE_NAME = 'cycle' THEN 'id' ELSE 'cycle_id' END)::uuid;
BEGIN
    INSERT INTO acted_mail (cycle_id, kind) SELECT cid, unnest(TG_ARGV) ON CONFLICT DO NOTHING;
    RETURN NULL;
END $$;
REVOKE ALL ON FUNCTION acted_mail_mark() FROM PUBLIC;

CREATE TRIGGER acted_mail_launch AFTER UPDATE OF status ON cycle FOR EACH ROW
    WHEN (coalesce(current_setting('surveys.act_as', true), '') <> '' AND OLD.status = 'draft' AND NEW.status = 'launched')
    EXECUTE FUNCTION acted_mail_mark('launched', 'access_approval', 'lists_wait', 'choose_peers', 'approve_list');
CREATE TRIGGER acted_mail_close AFTER UPDATE OF status ON cycle FOR EACH ROW
    WHEN (coalesce(current_setting('surveys.act_as', true), '') <> '' AND OLD.status = 'launched' AND NEW.status = 'closed')
    EXECUTE FUNCTION acted_mail_mark('closed');
CREATE TRIGGER acted_mail_peers_new AFTER INSERT ON cycle FOR EACH ROW
    WHEN (coalesce(current_setting('surveys.act_as', true), '') <> '' AND NEW.peers_open)
    EXECUTE FUNCTION acted_mail_mark('choose_peers', 'approve_list');
CREATE TRIGGER acted_mail_peers AFTER UPDATE OF peers_open ON cycle FOR EACH ROW
    WHEN (coalesce(current_setting('surveys.act_as', true), '') <> '' AND NEW.peers_open AND NOT OLD.peers_open)
    EXECUTE FUNCTION acted_mail_mark('choose_peers', 'approve_list');
CREATE TRIGGER acted_mail_list AFTER INSERT OR UPDATE ON peer_list FOR EACH ROW
    WHEN (coalesce(current_setting('surveys.act_as', true), '') <> '')
    EXECUTE FUNCTION acted_mail_mark('approve_list');
CREATE TRIGGER acted_mail_check AFTER UPDATE OF checked_at ON report FOR EACH ROW
    WHEN (coalesce(current_setting('surveys.act_as', true), '') <> '' AND NEW.checked_at IS NOT NULL
          AND OLD.checked_at IS NULL)
    EXECUTE FUNCTION acted_mail_mark('one_to_one');
CREATE TRIGGER acted_mail_release AFTER UPDATE OF released_at ON report FOR EACH ROW
    WHEN (coalesce(current_setting('surveys.act_as', true), '') <> '' AND NEW.released_at IS NOT NULL
          AND OLD.released_at IS NULL)
    EXECUTE FUNCTION acted_mail_mark('report_released', 'report_received', 'one_to_one');
CREATE TRIGGER acted_mail_share AFTER INSERT ON report_share FOR EACH ROW
    WHEN (coalesce(current_setting('surveys.act_as', true), '') <> '')
    EXECUTE FUNCTION acted_mail_mark('report_shared');

-- What the request itself would queue is not queued at all.
CREATE FUNCTION acted_mail_drop() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    RETURN NULL;
END $$;
REVOKE ALL ON FUNCTION acted_mail_drop() FROM PUBLIC;
CREATE TRIGGER acted_mail_drop BEFORE INSERT ON notify_added FOR EACH ROW
    WHEN (coalesce(current_setting('surveys.act_as', true), '') <> '') EXECUTE FUNCTION acted_mail_drop();
CREATE TRIGGER acted_mail_drop BEFORE INSERT ON notify_reopened FOR EACH ROW
    WHEN (coalesce(current_setting('surveys.act_as', true), '') <> '') EXECUTE FUNCTION acted_mail_drop();
CREATE TRIGGER acted_mail_drop BEFORE INSERT ON notify_outbox FOR EACH ROW
    WHEN (coalesce(current_setting('surveys.act_as', true), '') <> '') EXECUTE FUNCTION acted_mail_drop();
