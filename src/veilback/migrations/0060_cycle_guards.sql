-- Migration 0060 (guards that only Python covered until now). No BEGIN/COMMIT (the applier wraps the file).
--
-- 1-2. A row of a frozen list may not leave or enter a cycle by an UPDATE of its cycle_id: the guards of 0053 and 0008 looked
--      at the new cycle only, so a question of a launched cycle could be moved to a draft.
-- 3.   A cycle starts as a draft, so the launch guards (UPDATE triggers) always see it.
-- 4.   The "no 360 rows on a pulse wave" guard also covers a row that is moved there.
-- 5.   A 360 draft that already has 360 rows cannot be turned into a pulse wave.

-- 1. The 0053 definition plus the TG_OP = 'UPDATE' check. It guards pulse_wave, pulse_wave_question and pulse_segment_frame.
CREATE OR REPLACE FUNCTION pulse_wave_frozen() RETURNS trigger LANGUAGE plpgsql
    SET search_path = pg_catalog, public, pg_temp AS $$
DECLARE
    cid uuid := COALESCE(NEW.cycle_id, OLD.cycle_id);
    st  text;
    kd  text;
BEGIN
    IF TG_OP = 'UPDATE' THEN
        IF NEW.cycle_id IS DISTINCT FROM OLD.cycle_id THEN
            RAISE EXCEPTION 'a row of a pulse wave never moves to another cycle (pulse rule P1)';
        END IF;
    END IF;
    SELECT c.status, c.kind INTO st, kd FROM cycle c WHERE c.id = cid;
    IF st IS DISTINCT FROM 'draft' THEN
        RAISE EXCEPTION 'a pulse wave and its questions are frozen once the cycle has launched (pulse rule P1)';
    END IF;
    IF TG_OP <> 'DELETE' AND kd IS DISTINCT FROM 'pulse' THEN
        RAISE EXCEPTION 'only a pulse cycle has a wave (pulse rule P1)';
    END IF;
    RETURN COALESCE(NEW, OLD);
END $$;

-- 2. The 0008 definition plus the same check; still aimed at the web role only.
CREATE OR REPLACE FUNCTION cycle_question_draft_only() RETURNS trigger LANGUAGE plpgsql
    SET search_path = pg_catalog, public, pg_temp AS $$
DECLARE
    cid uuid := CASE WHEN TG_OP = 'DELETE' THEN OLD.cycle_id ELSE NEW.cycle_id END;
BEGIN
    -- guards the web role (the only writer of questions); migrations and the jobs' own seeds are not the target
    IF current_user = 'surveys_web' THEN
        IF TG_OP = 'UPDATE' THEN
            IF NEW.cycle_id IS DISTINCT FROM OLD.cycle_id THEN
                RAISE EXCEPTION 'a question never moves to another cycle (rule C1)';
            END IF;
        END IF;
        IF (SELECT status FROM cycle WHERE id = cid) IS DISTINCT FROM 'draft' THEN
            RAISE EXCEPTION 'the questions of a cycle change only while it is a draft (rule C1)';
        END IF;
    END IF;
    RETURN CASE WHEN TG_OP = 'DELETE' THEN OLD ELSE NEW END;
END $$;

-- 3. Every application role; the table owner (migrations, seeds of a finished cycle) can switch triggers off anyway.
CREATE FUNCTION cycle_starts_as_draft() RETURNS trigger LANGUAGE plpgsql
    SET search_path = pg_catalog, public, pg_temp AS $$
BEGIN
    IF NEW.status IS DISTINCT FROM 'draft'
       AND NOT pg_has_role(current_user, (SELECT c.relowner FROM pg_class c WHERE c.oid = TG_RELID), 'MEMBER') THEN
        RAISE EXCEPTION 'a cycle is created as a draft (rule C1)';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER cycle_starts_as_draft BEFORE INSERT ON cycle
    FOR EACH ROW EXECUTE FUNCTION cycle_starts_as_draft();

-- 4. OF cycle_id: an update of any other column (approve, done) cannot put a row into a pulse wave.
DROP TRIGGER participant_not_pulse ON participant;
CREATE TRIGGER participant_not_pulse BEFORE INSERT OR UPDATE OF cycle_id ON participant
    FOR EACH ROW EXECUTE FUNCTION pulse_refuse_360_rows();
DROP TRIGGER issuance_not_pulse ON issuance;
CREATE TRIGGER issuance_not_pulse BEFORE INSERT OR UPDATE OF cycle_id ON issuance
    FOR EACH ROW EXECUTE FUNCTION pulse_refuse_360_rows();

-- 5. The 0053 definition plus the second check.
CREATE OR REPLACE FUNCTION cycle_kind_lock() RETURNS trigger LANGUAGE plpgsql
    SET search_path = pg_catalog, public, pg_temp AS $$
BEGIN
    IF NEW.kind IS DISTINCT FROM OLD.kind THEN
        IF OLD.status <> 'draft' THEN
            RAISE EXCEPTION 'the kind of a cycle is fixed once it has left draft (pulse rule P1)';
        END IF;
        IF NEW.kind = 'pulse' AND (EXISTS (SELECT 1 FROM participant p WHERE p.cycle_id = NEW.id)
                                   OR EXISTS (SELECT 1 FROM cycle_question q WHERE q.cycle_id = NEW.id)
                                   OR EXISTS (SELECT 1 FROM issuance i WHERE i.cycle_id = NEW.id)) THEN
            RAISE EXCEPTION 'a 360 cycle with participants or questions cannot become a pulse wave (pulse rule P13)';
        END IF;
    END IF;
    RETURN NEW;
END $$;
