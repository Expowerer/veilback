-- Migration 0097. No BEGIN/COMMIT (the applier wraps the file).
--
-- Saved form templates: the question list of a 360 cycle under a name, to start a new draft from. A template is a copy
-- (the JSON of the question export), so a later change of the cycle or of the new draft never changes it. It holds
-- questions only: no people, no settings, nothing about answers.
CREATE TABLE form_template (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    name text NOT NULL UNIQUE CHECK (length(name) BETWEEN 1 AND 200),
    questions text NOT NULL CHECK (length(questions) <= 262144),
    created_by text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now()
);
GRANT SELECT, INSERT, DELETE ON form_template TO surveys_web;
