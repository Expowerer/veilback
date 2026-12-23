-- Migration 0108: how many «suggest questions» requests went to the outside AI today (web/ai_questions.py keeps the
-- limit per deployment). One row per day, a number: no cycle, no person, no text. No BEGIN/COMMIT.
CREATE TABLE ai_question_day (
    day  date PRIMARY KEY,
    used integer NOT NULL CHECK (used > 0)
);
GRANT SELECT, INSERT, UPDATE ON ai_question_day TO surveys_web;
