-- Migration 0054 (pulse / eNPS waves, slice 1: roster, segment frame, result). No BEGIN/COMMIT (the applier wraps the file).
--
-- Rules enforced here: P1 (audience frozen at launch, aggregated once), P13 (audience and issuance keyed by person_key,
-- NO time column, NO address column), P16 (roster rows are deleted in the aggregation transaction), P18 (no result
-- before close), P21 (one issuance per wave x person, no re-issue).
-- Anonymity split kept: the web role sees the roster (as it sees 360 issuance); the submit (relay) role gets nothing on
-- any pulse table; the web role still has nothing on submission / spent_token.

-- Who is asked in this wave: the whole active directory at launch (slice 1). Written while the cycle is a draft, in the
-- launch transaction; read-only after that.
CREATE TABLE pulse_audience (
    cycle_id   uuid NOT NULL REFERENCES pulse_wave (cycle_id),
    person_key text NOT NULL,
    PRIMARY KEY (cycle_id, person_key)
);

-- Who has been issued a ballot. No time column on purpose. P21: the primary key is the one-issuance rule.
CREATE TABLE pulse_issuance (
    cycle_id   uuid NOT NULL,
    person_key text NOT NULL,
    PRIMARY KEY (cycle_id, person_key),
    FOREIGN KEY (cycle_id, person_key) REFERENCES pulse_audience (cycle_id, person_key)
);

-- The fixed segment list of a wave and its headcounts (slice 2 fills it; frozen at launch like the questions).
CREATE TABLE pulse_segment_frame (
    cycle_id  uuid NOT NULL REFERENCES pulse_wave (cycle_id),
    dim       text NOT NULL CHECK (length(dim) BETWEEN 1 AND 100 AND dim <> 'total'),
    label     text NOT NULL CHECK (length(label) BETWEEN 1 AND 200),
    headcount integer NOT NULL CHECK (headcount >= 0),
    PRIMARY KEY (cycle_id, dim, label)
);
CREATE TRIGGER pulse_segment_frame_frozen BEFORE INSERT OR UPDATE OR DELETE ON pulse_segment_frame
    FOR EACH ROW EXECUTE FUNCTION pulse_wave_frozen();

-- One cell of a wave's result: the total (dim = label = 'total') or a segment. A hidden cell has no payload (P7).
CREATE TABLE pulse_result (
    cycle_id uuid NOT NULL REFERENCES pulse_wave (cycle_id),
    dim      text NOT NULL CHECK (length(dim) BETWEEN 1 AND 100),
    label    text NOT NULL CHECK (length(label) BETWEEN 1 AND 200),
    shown    boolean NOT NULL,
    payload  jsonb,
    PRIMARY KEY (cycle_id, dim, label),
    CONSTRAINT pulse_result_total_label CHECK ((dim = 'total') = (label = 'total')),
    CONSTRAINT pulse_result_hidden_empty CHECK (shown = (payload IS NOT NULL))
);

-- Roster guard. Insert: audience while draft, issuance while launched. Update: never. Delete: only after the wave is
-- closed (the aggregation function below, or the purge role).
CREATE FUNCTION pulse_roster_guard() RETURNS trigger LANGUAGE plpgsql
    SET search_path = pg_catalog, public, pg_temp AS $$
DECLARE
    st text;
BEGIN
    IF TG_OP = 'UPDATE' THEN
        RAISE EXCEPTION 'a pulse roster row is never changed (pulse rules P1, P21)';
    END IF;
    SELECT c.status INTO st FROM cycle c WHERE c.id = COALESCE(NEW.cycle_id, OLD.cycle_id);
    IF TG_OP = 'INSERT' THEN
        IF TG_TABLE_NAME = 'pulse_audience' AND st IS DISTINCT FROM 'draft' THEN
            RAISE EXCEPTION 'the audience is written before launch and frozen after it (pulse rule P1)';
        ELSIF TG_TABLE_NAME = 'pulse_issuance' AND st IS DISTINCT FROM 'launched' THEN
            RAISE EXCEPTION 'a ballot is issued only while the wave is launched (pulse rule P21)';
        END IF;
        RETURN NEW;
    END IF;
    IF st IS NULL OR st NOT IN ('closed', 'released', 'abandoned') THEN
        RAISE EXCEPTION 'roster rows are deleted only after the wave has closed (pulse rule P16)';
    END IF;
    RETURN OLD;
END $$;
CREATE TRIGGER pulse_audience_guard BEFORE INSERT OR UPDATE OR DELETE ON pulse_audience
    FOR EACH ROW EXECUTE FUNCTION pulse_roster_guard();
CREATE TRIGGER pulse_issuance_guard BEFORE INSERT OR UPDATE OR DELETE ON pulse_issuance
    FOR EACH ROW EXECUTE FUNCTION pulse_roster_guard();

-- Result guard. Insert: pulse wave, closed, not yet aggregated (P1, P18). Update and truncate: never. Delete: the purge
-- role only (the report-version style of 0047).
CREATE FUNCTION pulse_result_guard() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER
    SET search_path = pg_catalog, public, pg_temp AS $$
BEGIN
    IF TG_OP = 'INSERT' THEN
        IF NOT EXISTS (SELECT 1 FROM cycle c WHERE c.id = NEW.cycle_id AND c.kind = 'pulse' AND c.status = 'closed') THEN
            RAISE EXCEPTION 'a pulse result is written only for a closed pulse wave (pulse rule P18)';
        END IF;
        IF EXISTS (SELECT 1 FROM published_counts p WHERE p.cycle_id = NEW.cycle_id AND p.destroyed > 0) THEN
            RAISE EXCEPTION 'this wave was already aggregated (pulse rule P1)';
        END IF;
        RETURN NEW;
    END IF;
    IF TG_OP = 'DELETE' AND current_user = 'surveys_retention' THEN
        RETURN OLD;
    END IF;
    RAISE EXCEPTION 'a pulse result is kept read-only (pulse rule P1)';
END $$;
REVOKE ALL ON FUNCTION pulse_result_guard() FROM PUBLIC;
-- current_user inside a definer function is the owner: the retention check needs an invoker function for DELETE.
CREATE FUNCTION pulse_result_readonly() RETURNS trigger LANGUAGE plpgsql
    SET search_path = pg_catalog, public, pg_temp AS $$
BEGIN
    IF TG_OP = 'DELETE' AND current_user = 'surveys_retention' THEN
        RETURN OLD;
    END IF;
    RAISE EXCEPTION 'a pulse result is kept read-only (pulse rule P1)';
END $$;
CREATE TRIGGER pulse_result_insert_guard BEFORE INSERT ON pulse_result
    FOR EACH ROW EXECUTE FUNCTION pulse_result_guard();
CREATE TRIGGER pulse_result_readonly BEFORE UPDATE OR DELETE ON pulse_result
    FOR EACH ROW EXECUTE FUNCTION pulse_result_readonly();
CREATE TRIGGER pulse_result_no_truncate BEFORE TRUNCATE ON pulse_result
    FOR EACH STATEMENT EXECUTE FUNCTION pulse_result_readonly();

-- P16 / counts. The aggregate role has no privilege on the roster tables (same split as 360 issuance); it gets the issued
-- count and the roster delete through definer functions, called inside the aggregation transaction.
CREATE FUNCTION pulse_issued_count(p_cycle uuid) RETURNS integer LANGUAGE sql STABLE SECURITY DEFINER
    SET search_path = pg_catalog, public, pg_temp AS $$
    SELECT count(*)::integer FROM pulse_issuance WHERE cycle_id = p_cycle
$$;
REVOKE ALL ON FUNCTION pulse_issued_count(uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION pulse_issued_count(uuid) TO surveys_aggregate;

CREATE FUNCTION pulse_destroy_roster(p_cycle uuid) RETURNS integer LANGUAGE plpgsql SECURITY DEFINER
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
    DELETE FROM pulse_audience WHERE cycle_id = p_cycle;
    GET DIAGNOSTICS m = ROW_COUNT;
    RETURN n + m;
END $$;
REVOKE ALL ON FUNCTION pulse_destroy_roster(uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION pulse_destroy_roster(uuid) TO surveys_aggregate;

-- Grants. Submit gets nothing. Web: roster insert/select only (no update, no delete: the guard refuses them anyway).
GRANT SELECT, INSERT ON pulse_audience, pulse_issuance TO surveys_web;
GRANT SELECT, INSERT, UPDATE, DELETE ON pulse_segment_frame TO surveys_web;
GRANT SELECT ON pulse_segment_frame TO surveys_aggregate;
GRANT SELECT ON pulse_result TO surveys_web;
GRANT INSERT ON pulse_result TO surveys_aggregate;
