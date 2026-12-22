-- Migration 0071 (pulse: one breakdown dimension per wave; location and length of service; one open question).
-- No BEGIN/COMMIT (the applier wraps the file).

-- Where the person works and how long (a band, never the date of joining). NULL: the source says nothing.
ALTER TABLE directory
    ADD COLUMN location text CHECK (length(location) BETWEEN 1 AND 200),
    ADD COLUMN tenure_band text CHECK (tenure_band IN ('до 1 року', '1-3 роки', '3-5 років', 'понад 5 років'));

-- The one dimension of a wave, chosen at creation and frozen with the wave at launch (pulse_wave_frozen). One only:
-- two published breakdowns of one wave could be subtracted from each other. The default keeps the meaning of the
-- waves and callers that never chose.
ALTER TABLE pulse_wave ADD COLUMN seg_dim text NOT NULL DEFAULT 'department'
    CHECK (seg_dim IN ('none', 'department', 'location', 'tenure'));

-- At most one open question (scale 'text', already allowed by 0053) per wave.
CREATE UNIQUE INDEX pulse_wave_one_open_question ON pulse_wave_question (cycle_id) WHERE scale = 'text';

-- One dimension in the frame of a wave; the job takes the result's dimension from the frame.
CREATE FUNCTION pulse_one_dimension() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER
    SET search_path = pg_catalog, public, pg_temp AS $$
BEGIN
    IF EXISTS (SELECT 1 FROM pulse_segment_frame f WHERE f.cycle_id = NEW.cycle_id AND f.dim <> NEW.dim) THEN
        RAISE EXCEPTION 'a pulse wave is broken down by one dimension only';
    END IF;
    RETURN NEW;
END $$;
REVOKE ALL ON FUNCTION pulse_one_dimension() FROM PUBLIC;
CREATE TRIGGER pulse_segment_frame_one_dimension BEFORE INSERT OR UPDATE ON pulse_segment_frame
    FOR EACH ROW EXECUTE FUNCTION pulse_one_dimension();

-- A wave launches only with the frame of the dimension it was created with (or none).
CREATE FUNCTION pulse_launch_dimension() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER
    SET search_path = pg_catalog, public, pg_temp AS $$
BEGIN
    IF NEW.kind = 'pulse' AND OLD.status = 'draft' AND NEW.status = 'launched' AND EXISTS (
            SELECT 1 FROM pulse_segment_frame f JOIN pulse_wave w ON w.cycle_id = f.cycle_id
             WHERE f.cycle_id = NEW.id AND f.dim <> w.seg_dim) THEN
        RAISE EXCEPTION 'the frame of a wave is not the dimension it was created with';
    END IF;
    RETURN NEW;
END $$;
REVOKE ALL ON FUNCTION pulse_launch_dimension() FROM PUBLIC;
CREATE TRIGGER pulse_launch_dimension BEFORE UPDATE ON cycle
    FOR EACH ROW EXECUTE FUNCTION pulse_launch_dimension();
