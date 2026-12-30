-- Migration 0305 (how the forms of a new cycle are sent; one setting of the installation). No BEGIN/COMMIT (the applier
-- wraps the file).
--
-- `forms_together` stays a column of the cycle (0190): a cycle keeps the value it was created with. What changes is who
-- decides it: not HR on the settings page but the system administrator, once for every new cycle. true (the default, as
-- before): every form about a person waits for the approval of their list of colleagues. false: self, manager and report
-- forms go out at launch, colleagues when their list is approved.
CREATE TABLE send_mode (
    single         boolean PRIMARY KEY DEFAULT true CHECK (single),
    forms_together boolean NOT NULL
);
INSERT INTO send_mode (forms_together) VALUES (true);

-- Every change, append-only for the web role: it may read, and it writes only through the function below.
CREATE TABLE send_mode_log (
    id             bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    forms_together boolean NOT NULL,
    changed_by     text NOT NULL,
    changed_at     timestamptz NOT NULL DEFAULT now()
);
GRANT SELECT ON send_mode, send_mode_log TO surveys_web;

-- SECURITY DEFINER: the default is evaluated by whoever inserts a cycle.
CREATE FUNCTION send_mode_together() RETURNS boolean
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp AS $$
    SELECT forms_together FROM send_mode
$$;
ALTER TABLE cycle ALTER COLUMN forms_together SET DEFAULT send_mode_together();

-- true = changed (and logged); false = it already was so.
CREATE FUNCTION send_mode_set(p_actor text, p_together boolean) RETURNS boolean
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp AS $$
BEGIN
    UPDATE send_mode SET forms_together = p_together WHERE forms_together <> p_together;
    IF NOT FOUND THEN
        RETURN false;
    END IF;
    INSERT INTO send_mode_log (forms_together, changed_by) VALUES (p_together, p_actor);
    RETURN true;
END $$;
REVOKE ALL ON FUNCTION send_mode_set(text, boolean) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION send_mode_set(text, boolean) TO surveys_web;
