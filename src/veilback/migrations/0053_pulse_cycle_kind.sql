-- Migration 0053 (pulse / eNPS waves, slice 1: the cycle side). No BEGIN/COMMIT (the applier wraps the file).
--
-- A pulse wave IS a `cycle` row, so the keys, holders, relay, reshuffle, unlock and destroy path run unchanged. This
-- migration adds:
--   1. cycle.kind ('360' default | 'pulse'), fixed once the cycle leaves draft. A separate trigger, so the settings lock
--      (cycle_lock_settings, replaced by several later migrations) is not touched.
--   2. role 'pulse' in the one role CHECK a pulse wave needs (cycle_role_key). participant.role and issuance.role stay
--      4-valued on purpose: a pulse wave has no participants and no address-keyed issuance (refused below).
--      submission has no role column since 0032.
--   3. kind and role must agree: a pulse wave holds only the 'pulse' signing key, a 360 cycle never gets one.
--   4. pulse_series, pulse_wave, pulse_wave_question (pulse_theme is not part of slice 1).
-- Nothing here changes what a 360 cycle accepts or refuses.

-- 1.
ALTER TABLE cycle ADD COLUMN kind text NOT NULL DEFAULT '360'
    CONSTRAINT cycle_kind_check CHECK (kind IN ('360', 'pulse'));
GRANT SELECT (kind) ON cycle TO surveys_aggregate, surveys_retention;

CREATE FUNCTION cycle_kind_lock() RETURNS trigger LANGUAGE plpgsql
    SET search_path = pg_catalog, public, pg_temp AS $$
BEGIN
    IF OLD.status <> 'draft' AND NEW.kind IS DISTINCT FROM OLD.kind THEN
        RAISE EXCEPTION 'the kind of a cycle is fixed once it has left draft (pulse rule P1)';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER cycle_kind_lock BEFORE UPDATE ON cycle
    FOR EACH ROW EXECUTE FUNCTION cycle_kind_lock();

-- 2. The inline CHECK of 0001 is named cycle_role_key_role_check by Postgres.
ALTER TABLE cycle_role_key DROP CONSTRAINT cycle_role_key_role_check;
ALTER TABLE cycle_role_key ADD CONSTRAINT cycle_role_key_role_check
    CHECK (role IN ('self', 'manager', 'peer', 'report', 'pulse'));

-- 3.
CREATE FUNCTION cycle_role_key_kind() RETURNS trigger LANGUAGE plpgsql
    SET search_path = pg_catalog, public, pg_temp AS $$
BEGIN
    IF (NEW.role = 'pulse') IS DISTINCT FROM
       COALESCE((SELECT c.kind = 'pulse' FROM cycle c WHERE c.id = NEW.cycle_id), false) THEN
        RAISE EXCEPTION 'role pulse belongs to pulse waves only, and a pulse wave holds no other role (pulse rule P1)';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER cycle_role_key_kind BEFORE INSERT OR UPDATE ON cycle_role_key
    FOR EACH ROW EXECUTE FUNCTION cycle_role_key_kind();

-- A pulse wave has no 360 participants and no address-keyed issuance rows.
CREATE FUNCTION pulse_refuse_360_rows() RETURNS trigger LANGUAGE plpgsql
    SET search_path = pg_catalog, public, pg_temp AS $$
BEGIN
    IF EXISTS (SELECT 1 FROM cycle c WHERE c.id = NEW.cycle_id AND c.kind = 'pulse') THEN
        RAISE EXCEPTION 'a pulse wave has no 360 participant or issuance rows (pulse rule P13)';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER participant_not_pulse BEFORE INSERT ON participant
    FOR EACH ROW EXECUTE FUNCTION pulse_refuse_360_rows();
CREATE TRIGGER issuance_not_pulse BEFORE INSERT ON issuance
    FOR EACH ROW EXECUTE FUNCTION pulse_refuse_360_rows();

-- 4. A series is the recurring survey; a wave is one run of it.
CREATE TABLE pulse_series (
    id            uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    name          text NOT NULL CHECK (length(name) BETWEEN 1 AND 200),
    template_code text NOT NULL CHECK (length(template_code) BETWEEN 1 AND 100),
    free_text     boolean NOT NULL DEFAULT false,
    segment_dims  text[] NOT NULL DEFAULT '{}',
    created_by    text NOT NULL            -- person_key (0046), never an address
);

CREATE TABLE pulse_wave (
    cycle_id       uuid PRIMARY KEY REFERENCES cycle (id),
    series_id      uuid NOT NULL REFERENCES pulse_series (id),
    wave_no        integer NOT NULL CHECK (wave_no >= 1),
    closes_on      date NOT NULL,
    audience_count integer CHECK (audience_count IS NULL OR audience_count >= 0),
    CONSTRAINT pulse_wave_series_no UNIQUE (series_id, wave_no)
);

CREATE TABLE pulse_wave_question (
    cycle_id      uuid NOT NULL REFERENCES pulse_wave (cycle_id),
    position      integer NOT NULL CHECK (position >= 1),
    question_code text NOT NULL CHECK (length(question_code) BETWEEN 1 AND 100),
    scale         text NOT NULL CHECK (scale IN ('nps11', 'agree5', 'text')),
    PRIMARY KEY (cycle_id, position)
);

-- Wave and questions are written while the cycle is a draft and frozen from launch on; a wave row needs a pulse cycle.
CREATE FUNCTION pulse_wave_frozen() RETURNS trigger LANGUAGE plpgsql
    SET search_path = pg_catalog, public, pg_temp AS $$
DECLARE
    cid uuid := COALESCE(NEW.cycle_id, OLD.cycle_id);
    st  text;
    kd  text;
BEGIN
    SELECT c.status, c.kind INTO st, kd FROM cycle c WHERE c.id = cid;
    IF st IS DISTINCT FROM 'draft' THEN
        RAISE EXCEPTION 'a pulse wave and its questions are frozen once the cycle has launched (pulse rule P1)';
    END IF;
    IF TG_OP <> 'DELETE' AND kd IS DISTINCT FROM 'pulse' THEN
        RAISE EXCEPTION 'only a pulse cycle has a wave (pulse rule P1)';
    END IF;
    RETURN COALESCE(NEW, OLD);
END $$;
CREATE TRIGGER pulse_wave_frozen BEFORE INSERT OR UPDATE OR DELETE ON pulse_wave
    FOR EACH ROW EXECUTE FUNCTION pulse_wave_frozen();
CREATE TRIGGER pulse_wave_question_frozen BEFORE INSERT OR UPDATE OR DELETE ON pulse_wave_question
    FOR EACH ROW EXECUTE FUNCTION pulse_wave_frozen();

-- Launch guard (P1): a pulse wave launches only with its wave row, at least one question, and an audience_count that
-- equals the audience rows frozen with it (0054 creates pulse_audience; the function reads it at call time).
CREATE FUNCTION pulse_launch_guard() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER
    SET search_path = pg_catalog, public, pg_temp AS $$
DECLARE
    w pulse_wave%ROWTYPE;
BEGIN
    IF NEW.kind = 'pulse' AND OLD.status = 'draft' AND NEW.status = 'launched' THEN
        SELECT * INTO w FROM pulse_wave WHERE cycle_id = NEW.id;
        IF NOT FOUND OR NOT EXISTS (SELECT 1 FROM pulse_wave_question q WHERE q.cycle_id = NEW.id) THEN
            RAISE EXCEPTION 'a pulse wave launches only with its wave and its questions (pulse rule P1)';
        END IF;
        IF w.audience_count IS NULL OR w.audience_count < 1
           OR w.audience_count <> (SELECT count(*) FROM pulse_audience a WHERE a.cycle_id = NEW.id) THEN
            RAISE EXCEPTION 'a pulse wave launches only with its audience frozen and counted (pulse rule P1)';
        END IF;
    END IF;
    RETURN NEW;
END $$;
REVOKE ALL ON FUNCTION pulse_launch_guard() FROM PUBLIC;
CREATE TRIGGER pulse_launch_guard BEFORE UPDATE OF status ON cycle
    FOR EACH ROW EXECUTE FUNCTION pulse_launch_guard();

-- Grants. The web role builds series, waves and questions; the aggregate job and the purge role only read what they need.
GRANT SELECT, INSERT, UPDATE ON pulse_series TO surveys_web;
GRANT SELECT, INSERT, UPDATE, DELETE ON pulse_wave, pulse_wave_question TO surveys_web;
GRANT SELECT ON pulse_series, pulse_wave, pulse_wave_question TO surveys_aggregate;
