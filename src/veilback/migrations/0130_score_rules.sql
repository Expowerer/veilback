-- Migration 0130 (weights of the reviewer groups and score levels). No BEGIN/COMMIT (the applier wraps the file).
--
-- One setting for the installation: the weights of manager, colleagues and direct reports (whole numbers 0-10, not all
-- 0) and the two limits of the levels low / medium / high. Every change is a new row with who and when; the newest row
-- holds. Rows are never changed or deleted by the application.
CREATE TABLE score_rule (
    id             bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    weight_manager smallint NOT NULL CHECK (weight_manager BETWEEN 0 AND 10),
    weight_peer    smallint NOT NULL CHECK (weight_peer BETWEEN 0 AND 10),
    weight_report  smallint NOT NULL CHECK (weight_report BETWEEN 0 AND 10),
    level_medium   numeric(3, 2) NOT NULL,
    level_high     numeric(3, 2) NOT NULL,
    set_by         text,  -- NULL = the values this migration starts with
    set_at         timestamptz NOT NULL DEFAULT now(),
    CHECK (weight_manager + weight_peer + weight_report > 0),
    CHECK (1 < level_medium AND level_medium < level_high AND level_high <= 5)
);
INSERT INTO score_rule (weight_manager, weight_peer, weight_report, level_medium, level_high) VALUES (1, 1, 1, 3.01, 4.00);
GRANT SELECT, INSERT (weight_manager, weight_peer, weight_report, level_medium, level_high, set_by) ON score_rule TO surveys_web;

-- What a 360 cycle was launched with. NULL = launched before this migration: its scores keep the older formula. Written
-- by the launch itself (any way of launching), then never changed: a later setting does not touch a launched cycle.
ALTER TABLE cycle ADD COLUMN score_rules jsonb;
CREATE OR REPLACE VIEW view_as.cycle AS SELECT * FROM public.cycle;  -- see 0061
GRANT SELECT (score_rules) ON cycle TO surveys_aggregate;

CREATE FUNCTION cycle_score_rules() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER
    SET search_path = pg_catalog, public, pg_temp AS $$
BEGIN
    IF TG_OP = 'INSERT' THEN
        IF NEW.score_rules IS NOT NULL THEN
            RAISE EXCEPTION 'the score rules of a cycle are set by its launch';
        END IF;
        RETURN NEW;
    END IF;
    IF NEW.score_rules IS DISTINCT FROM OLD.score_rules THEN
        RAISE EXCEPTION 'the score rules of a cycle are set by its launch and never change';
    END IF;
    IF OLD.status = 'draft' AND NEW.status = 'launched' AND NEW.kind = '360' THEN
        SELECT jsonb_build_object('formula', 2, 'manager', r.weight_manager, 'peer', r.weight_peer,
                                  'report', r.weight_report, 'medium', r.level_medium, 'high', r.level_high)
          INTO STRICT NEW.score_rules FROM score_rule r ORDER BY r.id DESC LIMIT 1;
    END IF;
    RETURN NEW;
END $$;
REVOKE ALL ON FUNCTION cycle_score_rules() FROM PUBLIC;
CREATE TRIGGER cycle_score_rules BEFORE INSERT OR UPDATE ON cycle FOR EACH ROW EXECUTE FUNCTION cycle_score_rules();
