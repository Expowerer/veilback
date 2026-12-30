-- Migration 0290 (competencies with descriptions, and the library of materials with links; both kept by HR).
-- No BEGIN/COMMIT (the applier wraps the file).
--
-- Texts and links only: nothing here names a cycle, a person who was assessed or an answer. `*_key` = the name without
-- case and extra spaces (core/competency_map.py), the same key a question's competency is matched by.
CREATE TABLE competency_info (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    name text NOT NULL CHECK (length(name) BETWEEN 1 AND 100),
    name_key text NOT NULL UNIQUE CHECK (name_key <> ''),
    description_uk text NOT NULL CHECK (length(description_uk) BETWEEN 1 AND 2000),
    description_en text NOT NULL DEFAULT '' CHECK (length(description_en) <= 2000),
    updated_by text NOT NULL,
    updated_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE library_material (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    title text NOT NULL CHECK (length(title) BETWEEN 1 AND 200),
    url text NOT NULL CHECK (url LIKE 'https://%' AND length(url) <= 500),
    competency text NOT NULL CHECK (length(competency) BETWEEN 1 AND 100),
    competency_key text NOT NULL CHECK (competency_key <> ''),
    updated_by text NOT NULL,
    updated_at timestamptz NOT NULL DEFAULT now()
);
GRANT SELECT, INSERT, DELETE ON competency_info, library_material TO surveys_web;
GRANT UPDATE (name, name_key, description_uk, description_en, updated_by, updated_at) ON competency_info TO surveys_web;
GRANT UPDATE (title, url, competency, competency_key, updated_by, updated_at) ON library_material TO surveys_web;
