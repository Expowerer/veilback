-- Migration 0082 (interface language saved per person). No BEGIN/COMMIT (the applier wraps the file).
--
-- One row per person who has a saved language: the person key (0046) and 'uk' or 'en'. No timestamp on purpose: it would
-- say when somebody was active. The web app writes it for the signed-in person only, the sender reads it to choose the
-- language of that person's mail, the retention job removes it with the person.
CREATE TABLE person_language (
    person_key text PRIMARY KEY,
    lang       text NOT NULL CHECK (lang IN ('uk', 'en'))
);
GRANT SELECT, INSERT, UPDATE ON person_language TO surveys_web;

-- Sender: a recipient address to its person key (two columns of the directory, nothing else), then the language.
GRANT SELECT (work_email, person_key) ON directory TO surveys_notify;
GRANT SELECT ON person_language TO surveys_notify;

-- Retention: the directory copy keeps no history, so the purge job keeps the clock of a missing person itself (as
-- `directory_gone` does for the sign-in markers, which are kept by address and so cannot be joined to a person key).
CREATE TABLE person_language_gone (
    person_key       text PRIMARY KEY,
    first_missing_at timestamptz NOT NULL
);
GRANT SELECT (person_key) ON directory TO surveys_retention;
GRANT SELECT (person_key), DELETE ON person_language TO surveys_retention;
GRANT SELECT, INSERT, DELETE ON person_language_gone TO surveys_retention;
