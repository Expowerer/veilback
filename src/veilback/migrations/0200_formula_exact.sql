-- Migration 0200 (formula 3: exact figures to the end). No BEGIN/COMMIT (the applier wraps the file).
--
-- A 360 cycle launched under the rules of 0190 stores formula 3 with its score rules; its totals and topic scores are
-- made from the answers as exact fractions and only the shown figure is rounded (core/scoring.py). A cycle that is not
-- under those rules keeps formula 2. Stored rules and reports are not touched. The trigger `cycle_a_owner_rules` fires
-- first (name order), so NEW.owner_rules is set already.
CREATE OR REPLACE FUNCTION cycle_score_rules() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER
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
        SELECT jsonb_build_object('formula', CASE WHEN NEW.owner_rules THEN 3 ELSE 2 END, 'manager', r.weight_manager,
                                  'peer', r.weight_peer, 'report', r.weight_report, 'medium', r.level_medium,
                                  'high', r.level_high)
          INTO STRICT NEW.score_rules FROM score_rule r ORDER BY r.id DESC LIMIT 1;
    END IF;
    RETURN NEW;
END $$;
