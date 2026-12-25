-- Migration 0160. No BEGIN/COMMIT (the applier wraps the file).
--
-- The library of recommendations («Бібліотека рекомендацій»): texts HR writes and approves, each with the conditions it
-- fits: a competency, a score range, the role of the reviewed person and who scored low. It holds texts only: nothing
-- about a cycle, a person or an answer. core/tip_library.py picks one for a topic of a report.
--
-- What the database itself keeps, whatever the web role sends: only an approved text can be offered; a text is approved
-- exactly as it stands (any change of the words or the conditions makes it a draft again); nothing is deleted, only
-- retired; every step is in the history with who and when.
CREATE TABLE recommendation (
    id           uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    competency   text NOT NULL CHECK (length(competency) BETWEEN 1 AND 100 AND competency = btrim(competency)),
    score_from   numeric(2, 1) NOT NULL,
    score_to     numeric(2, 1) NOT NULL,
    person_role  text NOT NULL DEFAULT 'any' CHECK (person_role IN ('any', 'employee', 'manager')),
    low_group    text NOT NULL DEFAULT 'any' CHECK (low_group IN ('any', 'manager', 'peer', 'report')),
    text_uk      text NOT NULL CHECK (length(btrim(text_uk)) BETWEEN 1 AND 2000),
    text_en      text NOT NULL DEFAULT '' CHECK (length(text_en) <= 2000),
    state        text NOT NULL DEFAULT 'draft' CHECK (state IN ('draft', 'approved', 'retired')),
    version      integer NOT NULL DEFAULT 1,
    created_by   text NOT NULL,
    created_at   timestamptz NOT NULL DEFAULT now(),
    changed_by   text NOT NULL,
    changed_at   timestamptz NOT NULL DEFAULT now(),
    approved_by  text,
    approved_at  timestamptz,
    CONSTRAINT recommendation_scores CHECK (score_from >= 1 AND score_from <= score_to AND score_to <= 3),
    CONSTRAINT recommendation_approval CHECK ((state = 'approved') = (approved_by IS NOT NULL)
                                              AND (approved_by IS NULL) = (approved_at IS NULL))
);
-- A double click, or the same text for the same conditions twice, is one text.
CREATE UNIQUE INDEX recommendation_once ON recommendation
    (lower(competency), score_from, score_to, person_role, low_group, md5(text_uk)) WHERE state <> 'retired';

CREATE TABLE recommendation_history (
    id                bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    recommendation_id uuid NOT NULL REFERENCES recommendation (id),
    version           integer NOT NULL,
    action            text NOT NULL CHECK (action IN ('created', 'changed', 'approved', 'taken_back', 'retired', 'restored')),
    actor             text NOT NULL,
    at                timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX recommendation_history_of ON recommendation_history (recommendation_id, id);

CREATE FUNCTION recommendation_guard() RETURNS trigger LANGUAGE plpgsql SET search_path = pg_catalog, public, pg_temp AS $$
DECLARE
    changed boolean;
BEGIN
    IF TG_OP = 'INSERT' THEN
        IF NEW.state <> 'draft' THEN
            RAISE EXCEPTION 'a new recommendation starts as a draft';
        END IF;
        NEW.version := 1;
        RETURN NEW;
    END IF;
    changed := (NEW.competency, NEW.score_from, NEW.score_to, NEW.person_role, NEW.low_group, NEW.text_uk, NEW.text_en)
        IS DISTINCT FROM
        (OLD.competency, OLD.score_from, OLD.score_to, OLD.person_role, OLD.low_group, OLD.text_uk, OLD.text_en);
    IF changed AND (OLD.state = 'retired' OR NEW.state <> 'draft') THEN
        RAISE EXCEPTION 'a changed recommendation is a draft, and a retired one does not change';
    END IF;
    IF NEW.state = 'approved' AND OLD.state = 'retired' THEN
        RAISE EXCEPTION 'only a draft recommendation can be approved';
    END IF;
    NEW.version := OLD.version + changed::integer;
    NEW.changed_at := now();
    IF NEW.state <> 'approved' THEN
        NEW.approved_by := NULL;
        NEW.approved_at := NULL;
    ELSIF OLD.state = 'approved' THEN
        NEW.approved_by := OLD.approved_by;
        NEW.approved_at := OLD.approved_at;
    ELSE
        NEW.approved_by := NEW.changed_by;
        NEW.approved_at := now();
    END IF;
    RETURN NEW;
END $$;
REVOKE ALL ON FUNCTION recommendation_guard() FROM PUBLIC;
CREATE TRIGGER recommendation_guard BEFORE INSERT OR UPDATE ON recommendation
    FOR EACH ROW EXECUTE FUNCTION recommendation_guard();

-- Written by the owner of the function: the web role can read the history and cannot write it.
CREATE FUNCTION recommendation_log() RETURNS trigger
    LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp AS $$
DECLARE
    what text;
BEGIN
    IF TG_OP = 'INSERT' THEN
        what := 'created';
    ELSIF NEW.version <> OLD.version THEN
        what := 'changed';
    ELSIF NEW.state <> OLD.state THEN
        what := CASE WHEN NEW.state = 'approved' THEN 'approved' WHEN NEW.state = 'retired' THEN 'retired'
                     WHEN OLD.state = 'approved' THEN 'taken_back' ELSE 'restored' END;
    ELSE
        RETURN NULL;
    END IF;
    INSERT INTO recommendation_history (recommendation_id, version, action, actor)
    VALUES (NEW.id, NEW.version, what, NEW.changed_by);
    RETURN NULL;
END $$;
REVOKE ALL ON FUNCTION recommendation_log() FROM PUBLIC;
CREATE TRIGGER recommendation_log AFTER INSERT OR UPDATE ON recommendation
    FOR EACH ROW EXECUTE FUNCTION recommendation_log();

GRANT SELECT ON recommendation, recommendation_history TO surveys_web;
GRANT INSERT (competency, score_from, score_to, person_role, low_group, text_uk, text_en, created_by, changed_by)
    ON recommendation TO surveys_web;
GRANT UPDATE (competency, score_from, score_to, person_role, low_group, text_uk, text_en, state, changed_by)
    ON recommendation TO surveys_web;
