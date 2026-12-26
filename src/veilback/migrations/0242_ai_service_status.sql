-- Migration 0242 (can the comments of a cycle be summarised at all?). No BEGIN/COMMIT (the applier wraps the file).
--
-- The key of the AI service belongs to the process that opens the reports, not to the web app. The unlock service says here
-- whether it has one, so the web app does not launch a cycle whose comments nobody could summarise. Not a key, only yes
-- or no. No row, or an old one = not known, and the launch is not stopped by it.
CREATE TABLE ai_service_status (
    one       boolean PRIMARY KEY DEFAULT true CHECK (one),
    ready     boolean NOT NULL,
    last_seen timestamptz NOT NULL DEFAULT now()
);
GRANT SELECT ON ai_service_status TO surveys_web;
GRANT SELECT, INSERT, UPDATE ON ai_service_status TO surveys_aggregate;
