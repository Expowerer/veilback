-- Migration 0111 (no close mail while a cancellation is pending). No BEGIN/COMMIT (the applier wraps the file).
--
-- A cancel request (0076) closes a launched cycle at once and the job cancels it later. In between it looks like any
-- closed cycle, so the notification sender has to see the request. Only the cycle id: not who asked or why.
GRANT SELECT (cycle_id) ON cycle_cancel_request TO surveys_notify;
