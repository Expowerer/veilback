-- Migration 0078 (pulse run by a small group: audience of a wave). No BEGIN/COMMIT (the applier wraps the file).

-- Who a wave asks: the whole company (default), chosen departments, or named people. Chosen with the draft, applied
-- in the launch transaction; the wave row (and so this column) is frozen at launch (pulse_wave_frozen).
ALTER TABLE pulse_wave ADD COLUMN audience_kind text NOT NULL DEFAULT 'all'
    CHECK (audience_kind IN ('all', 'departments', 'people'));

-- The chosen department labels, or the chosen people by person key. The person rows are deleted by the launch, so no
-- second list of who was asked outlives the frozen audience (pulse_audience, destroyed at aggregation).
CREATE TABLE pulse_audience_pick (
    cycle_id uuid NOT NULL REFERENCES pulse_wave (cycle_id) ON DELETE CASCADE,
    value    text NOT NULL CHECK (length(value) BETWEEN 1 AND 200),
    PRIMARY KEY (cycle_id, value)
);
GRANT SELECT, INSERT, DELETE ON pulse_audience_pick TO surveys_web;

-- Mails of a wave (invitation, reminders, closing): the sender needs the addresses of the frozen audience. It gets them
-- through this one function and no table: the audience only, never who took a ballot, and nothing once the roster is
-- destroyed or the wave is still a draft.
CREATE FUNCTION pulse_mail_recipients(p_cycle uuid) RETURNS TABLE (email text) LANGUAGE sql STABLE
    SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp AS $$
    SELECT d.work_email FROM pulse_audience a JOIN directory d ON d.person_key = a.person_key
      JOIN cycle c ON c.id = a.cycle_id
     WHERE a.cycle_id = p_cycle AND c.kind = 'pulse' AND c.status <> 'draft' AND d.work_email IS NOT NULL
$$;
REVOKE ALL ON FUNCTION pulse_mail_recipients(uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION pulse_mail_recipients(uuid) TO surveys_notify;

-- The queue rows of a wave are a second list of who was asked. They go once the roster itself is destroyed; a mail still
-- waiting to be sent goes at the next pass after it was sent.
CREATE FUNCTION pulse_mail_forget() RETURNS void LANGUAGE sql SECURITY DEFINER
    SET search_path = pg_catalog, public, pg_temp AS $$
    DELETE FROM notify_outbox o USING cycle c
     WHERE c.id = o.cycle_id AND c.kind = 'pulse' AND c.status IN ('closed', 'released', 'abandoned')
       AND o.status <> 'pending' AND NOT EXISTS (SELECT 1 FROM pulse_audience a WHERE a.cycle_id = c.id)
$$;
REVOKE ALL ON FUNCTION pulse_mail_forget() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION pulse_mail_forget() TO surveys_notify;

-- HR re-issue of a lost pulse ballot (rule L5, as for a 360 form, 0034): once per person and wave, audited. A ballot
-- that was taken and lost with the tab cannot be rebuilt, so the issuance row goes and the person takes a new one. If
-- the first answer had reached the relay after all, the person counts twice: the job therefore counts the re-issues as
-- issued ballots and raises its thresholds by their number (A1: k + r). No time column; nobody but the two functions
-- below reads or writes the table.
CREATE TABLE pulse_reissue (
    cycle_id   uuid NOT NULL REFERENCES pulse_wave (cycle_id) ON DELETE CASCADE,
    person_key text NOT NULL,
    PRIMARY KEY (cycle_id, person_key)
);

-- One issuance row may go while the wave is launched: the one whose re-issue was just recorded (surveys_web has no
-- DELETE on the table, so only reissue_pulse_ballot does it).
CREATE OR REPLACE FUNCTION pulse_roster_guard() RETURNS trigger LANGUAGE plpgsql
    SET search_path = pg_catalog, public, pg_temp AS $$
DECLARE
    st text;
BEGIN
    SELECT c.status INTO st FROM cycle c WHERE c.id = COALESCE(NEW.cycle_id, OLD.cycle_id);
    IF TG_OP = 'UPDATE' THEN
        IF TG_TABLE_NAME = 'pulse_issuance' AND st IN ('closed', 'released', 'abandoned') THEN
            IF NEW.blinded_hash IS NULL AND (NEW.cycle_id, NEW.person_key) = (OLD.cycle_id, OLD.person_key) THEN
                RETURN NEW;
            END IF;
        END IF;
        RAISE EXCEPTION 'a pulse roster row is never changed (pulse rules P1, P21)';
    END IF;
    IF TG_OP = 'INSERT' THEN
        IF TG_TABLE_NAME = 'pulse_audience' AND st IS DISTINCT FROM 'draft' THEN
            RAISE EXCEPTION 'the audience is written before launch and frozen after it (pulse rule P1)';
        ELSIF TG_TABLE_NAME = 'pulse_issuance' AND st IS DISTINCT FROM 'launched' THEN
            RAISE EXCEPTION 'a ballot is issued only while the wave is launched (pulse rule P21)';
        END IF;
        RETURN NEW;
    END IF;
    IF st = 'launched' AND TG_TABLE_NAME = 'pulse_issuance' THEN
        IF EXISTS (SELECT 1 FROM pulse_reissue r WHERE r.cycle_id = OLD.cycle_id AND r.person_key = OLD.person_key) THEN
            RETURN OLD;
        END IF;
    END IF;
    IF st IS NULL OR st NOT IN ('closed', 'released', 'abandoned') THEN
        RAISE EXCEPTION 'roster rows are deleted only after the wave has closed (pulse rule P16)';
    END IF;
    RETURN OLD;
END $$;

-- The same SV1xx codes as reissue_ballot (0034): SV101 not asked in a launched wave, SV103 already re-issued, SV104 no
-- ballot taken yet. Any refusal rolls the whole call back.
CREATE FUNCTION reissue_pulse_ballot(p_cycle uuid, p_email text, p_actor text) RETURNS void
    LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp AS $$
DECLARE
    pkey text;
BEGIN
    PERFORM 1 FROM cycle WHERE id = p_cycle AND kind = 'pulse' AND status = 'launched' FOR SHARE;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'not a launched wave (rule L5)' USING ERRCODE = 'SV101';
    END IF;
    SELECT a.person_key INTO pkey FROM pulse_audience a JOIN directory d ON d.person_key = a.person_key
     WHERE a.cycle_id = p_cycle AND lower(d.work_email) = lower(p_email) LIMIT 1;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'this person is not asked in the wave (rule L5)' USING ERRCODE = 'SV101';
    END IF;
    INSERT INTO pulse_reissue (cycle_id, person_key) VALUES (p_cycle, pkey) ON CONFLICT DO NOTHING;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'already re-issued once (rule L5)' USING ERRCODE = 'SV103';
    END IF;
    DELETE FROM pulse_issuance WHERE cycle_id = p_cycle AND person_key = pkey;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'no ballot was issued to this person yet (rule L5)' USING ERRCODE = 'SV104';
    END IF;
    INSERT INTO cycle_audit (cycle_id, action, actor, detail)
    VALUES (p_cycle, 'ballot_reissue', p_actor, left('повторна видача бюлетеня пульсу: ' || lower(p_email), 200));
END $$;
REVOKE ALL ON FUNCTION reissue_pulse_ballot(uuid, text, text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION reissue_pulse_ballot(uuid, text, text) TO surveys_web;

-- The job's view: the number of re-issues (r), and "ballots issued" including the ones that were replaced.
CREATE FUNCTION pulse_reissue_count(p_cycle uuid) RETURNS integer LANGUAGE sql STABLE SECURITY DEFINER
    SET search_path = pg_catalog, public, pg_temp AS $$
    SELECT count(*)::integer FROM pulse_reissue WHERE cycle_id = p_cycle
$$;
REVOKE ALL ON FUNCTION pulse_reissue_count(uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION pulse_reissue_count(uuid) TO surveys_aggregate;

CREATE OR REPLACE FUNCTION pulse_issued_count(p_cycle uuid) RETURNS integer LANGUAGE sql STABLE SECURITY DEFINER
    SET search_path = pg_catalog, public, pg_temp AS $$
    SELECT (SELECT count(*) FROM pulse_issuance WHERE cycle_id = p_cycle)::integer
         + (SELECT count(*) FROM pulse_reissue WHERE cycle_id = p_cycle)::integer
$$;

-- P16: the re-issue rows name people, so they go with the roster.
CREATE OR REPLACE FUNCTION pulse_destroy_roster(p_cycle uuid) RETURNS integer LANGUAGE plpgsql SECURITY DEFINER
    SET search_path = pg_catalog, public, pg_temp AS $$
DECLARE
    n integer;
    m integer;
BEGIN
    IF NOT EXISTS (SELECT 1 FROM cycle WHERE id = p_cycle AND kind = 'pulse' AND status IN ('closed', 'abandoned', 'released')) THEN
        RAISE EXCEPTION 'the roster of a pulse wave is destroyed only after it has closed (pulse rule P16)';
    END IF;
    DELETE FROM pulse_issuance WHERE cycle_id = p_cycle;
    GET DIAGNOSTICS n = ROW_COUNT;
    DELETE FROM pulse_reissue WHERE cycle_id = p_cycle;
    DELETE FROM pulse_audience WHERE cycle_id = p_cycle;
    GET DIAGNOSTICS m = ROW_COUNT;
    RETURN n + m;
END $$;
