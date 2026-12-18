-- Migration 0014 (audit actions of the later blocks). No BEGIN/COMMIT (the
-- applier wraps the file).
--
-- cycle_audit grows from the single C4 'abandon' action to every audited step of the remaining blocks, written once
-- here so that the block migrations (0015+) never redefine this CHECK in parallel. `holder` becomes optional (only
-- abandon and unlock rows name one); `detail` is a short fixed text, never key material, share bytes, ciphertext or
-- answer content (U9).
ALTER TABLE cycle_audit DROP CONSTRAINT cycle_audit_action_check;
ALTER TABLE cycle_audit ADD CONSTRAINT cycle_audit_action_check CHECK (action IN (
    'abandon',
    'participants',                                  -- cycle-setup: participant list generated / changed (C)
    'launch', 'remind',                              -- launch-reminders (K)
    'unlock_open', 'unlock_expire', 'unlock_cancel',
    'unlock_share', 'unlock_run',                    -- unlock-holders (U9)
    'calibrate', 'release', 'revoke'                 -- calibrate-release (V)
));
ALTER TABLE cycle_audit ALTER COLUMN holder DROP NOT NULL;
ALTER TABLE cycle_audit ADD COLUMN detail text CHECK (detail IS NULL OR length(detail) <= 200);
GRANT INSERT ON cycle_audit TO surveys_web;
GRANT USAGE ON SEQUENCE cycle_audit_id_seq TO surveys_web;
