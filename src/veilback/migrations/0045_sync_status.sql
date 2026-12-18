-- Migration 0045. No BEGIN/COMMIT (the applier wraps the file).
--
-- When each synced copy (the directory, the grants) last succeeded. The sync job writes the row in the SAME
-- transaction as the replace-all, so the stamp is never newer than the data. The web app reads it and refuses
-- privileged actions when a copy is older than the configured maximum age, or when a type has no row (never synced).
CREATE TABLE sync_status (
    sync_type       text PRIMARY KEY CHECK (sync_type IN ('directory', 'grants')),
    last_success_at timestamptz NOT NULL
);
GRANT SELECT, INSERT, UPDATE ON sync_status TO surveys_sync;
GRANT SELECT ON sync_status TO surveys_web;
