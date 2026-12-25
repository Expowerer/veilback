-- Migration 0175 (team report). No BEGIN/COMMIT (the applier wraps the file).
--
-- The team report names the people whose manager was fixed at launch (`report_recipient`, by address). An address can get
-- a new owner later, so the name is taken only from a person who was under review in that cycle (0087).
GRANT SELECT ON cycle_reviewee_person TO surveys_web;
