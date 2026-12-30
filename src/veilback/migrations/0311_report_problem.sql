-- Migration 0311 («Повідомити про проблему» on the report page: a short text that the sender job mails to the support
-- contact). No BEGIN/COMMIT (the applier wraps the file).
--
-- The row holds the cycle, the sender and the text, never whose report it was and nothing of a report. The text is
-- emptied when the letter has gone or is given up.

CREATE TABLE report_problem (
    id        bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    cycle_id  uuid NOT NULL REFERENCES cycle (id) ON DELETE CASCADE,
    sender    text NOT NULL,
    recipient text NOT NULL,
    body      text CHECK (length(body) <= 500),
    status    text NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'sent', 'dropped_dev', 'failed')),
    attempts  integer NOT NULL DEFAULT 0,
    at        timestamptz NOT NULL DEFAULT now()
);
GRANT SELECT, UPDATE (status, attempts, body), DELETE ON report_problem TO surveys_notify;

-- 'ok' | 'limit' | 'empty'. The limit is per 24 hours: 3 letters of one person, 30 of everybody.
CREATE FUNCTION report_problem_add(p_actor text, p_cycle uuid, p_recipient text, p_body text)
    RETURNS text LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp AS $$
DECLARE
    what text := btrim(coalesce(p_body, ''));
BEGIN
    IF coalesce(current_setting('surveys.act_as', true), '') <> '' THEN RETURN 'limit'; END IF;
    IF what = '' OR length(what) > 500 THEN RETURN 'empty'; END IF;
    PERFORM pg_advisory_xact_lock(hashtext('report_problem'));
    IF (SELECT count(*) FROM report_problem WHERE sender = lower(p_actor) AND at > now() - interval '24 hours') >= 3
       OR (SELECT count(*) FROM report_problem WHERE at > now() - interval '24 hours') >= 30 THEN
        RETURN 'limit';
    END IF;
    INSERT INTO report_problem (cycle_id, sender, recipient, body) VALUES (p_cycle, lower(p_actor), p_recipient, what);
    RETURN 'ok';
END $$;
REVOKE ALL ON FUNCTION report_problem_add(text, uuid, text, text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION report_problem_add(text, uuid, text, text) TO surveys_web;
