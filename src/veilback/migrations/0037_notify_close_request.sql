-- Migration 0037 (RULES X10). No BEGIN/COMMIT (the applier wraps the file).
--
-- A cycle closed by hand before closes_at (or without closes_at) has no close timestamp for the sender to key on, so
-- HR asks for the "closed" mail with a button. One row per cycle (the primary key makes a repeat click a no-op); the
-- sender expands it into the all-participants `closed` outbox rows (slot 'once', so the automatic path and this one
-- can never both send) and stamps processed_at. Web only asks; it never reads or writes the outbox.
CREATE TABLE notify_close_request (
    cycle_id     uuid PRIMARY KEY REFERENCES cycle (id),
    requested_by text NOT NULL,
    requested_at timestamptz NOT NULL DEFAULT now(),
    processed_at timestamptz
);
GRANT SELECT, INSERT ON notify_close_request TO surveys_web;
GRANT SELECT, UPDATE (processed_at) ON notify_close_request TO surveys_notify;
