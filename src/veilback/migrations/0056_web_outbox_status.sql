-- Migration 0056. No BEGIN/COMMIT (the applier wraps the file).
--
-- The System screen shows how many notification mails wait or failed. The web role may read ONLY the status column of
-- the outbox: not the recipient, the cycle or the slot, so it still cannot learn whom a mail goes to.
GRANT SELECT (status) ON notify_outbox TO surveys_web;
