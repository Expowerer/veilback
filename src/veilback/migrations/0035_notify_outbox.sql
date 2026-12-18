-- Migration 0035. No BEGIN/COMMIT (the applier wraps the file).
--
-- Email notifications. A NEW role `surveys_notify` (the sender container), an outbox, and a one-per-day manual
-- reminder request. The notifier sees cycle-level facts only: it has NO privilege on submission, spent_token,
-- issuance, keys or receipts, and no column privilege on participant.done (X2: a mail can never depend on who has
-- answered). Rows carry no answer and no per-person participation state.

DO $$ BEGIN
    IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'surveys_notify') THEN
        CREATE ROLE surveys_notify NOLOGIN;
    END IF;
END $$;
GRANT USAGE ON SCHEMA public TO surveys_notify;
DO $$ BEGIN
    EXECUTE format('GRANT CONNECT ON DATABASE %I TO surveys_notify', current_database());
END $$;

-- One row per mail to send. (kind, cycle_id, recipient, slot) is the dedupe key (X3): a one-shot event uses the slot
-- 'once' (a released report: its release timestamp), a reminder its Kyiv slot date 'YYYY-MM-DD'.
CREATE TABLE notify_outbox (
    id         bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    kind       text NOT NULL CHECK (kind IN ('launched', 'deadline_near', 'closed', 'report_released', 'reminder_manual')),
    cycle_id   uuid NOT NULL REFERENCES cycle (id),
    recipient  text NOT NULL,
    slot       text NOT NULL,
    status     text NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'sent', 'failed', 'dropped_dev', 'expired')),
    attempts   integer NOT NULL DEFAULT 0,
    created_at timestamptz NOT NULL DEFAULT now(),
    sent_at    timestamptz,
    CONSTRAINT notify_outbox_unique UNIQUE (kind, cycle_id, recipient, slot)
);
CREATE INDEX notify_outbox_pending ON notify_outbox (status) WHERE status = 'pending';

-- The «Нагадати» click (K9, X7): it only asks for ONE all-participants reminder at the next slot, at most once per
-- cycle per Kyiv day (the primary key). The sender expands it into outbox rows at the slot and stamps processed_at.
CREATE TABLE notify_request (
    cycle_id      uuid NOT NULL REFERENCES cycle (id),
    requested_day date NOT NULL,
    slot          text NOT NULL,
    requested_by  text NOT NULL,
    processed_at  timestamptz,
    PRIMARY KEY (cycle_id, requested_day)
);

-- Web: only asks (and reads its own request to say "already queued"). Never reads or writes the outbox.
GRANT SELECT, INSERT ON notify_request TO surveys_web;

-- Sender: the columns it needs of cycle / participant / report (participant.done is deliberately NOT granted),
-- the outbox, the request table, and audit rows (one per batch: kind + count).
GRANT SELECT (id, name, status, closes_at, launched_at) ON cycle TO surveys_notify;
GRANT SELECT (cycle_id, reviewer, reviewee, approved) ON participant TO surveys_notify;
GRANT SELECT (cycle_id, reviewee, released_at) ON report TO surveys_notify;
GRANT SELECT, INSERT, UPDATE, DELETE ON notify_outbox TO surveys_notify;
GRANT SELECT, UPDATE (processed_at) ON notify_request TO surveys_notify;
GRANT INSERT ON cycle_audit TO surveys_notify;
GRANT USAGE ON SEQUENCE cycle_audit_id_seq TO surveys_notify;

-- 'notify' (a sent batch) joins the cycle_audit actions (V5). The list is read from the live constraint and extended.
DO $$
DECLARE
    def text;
    newdef text;
BEGIN
    SELECT pg_get_constraintdef(oid) INTO def FROM pg_constraint
     WHERE conname = 'cycle_audit_action_check' AND conrelid = 'cycle_audit'::regclass;
    newdef := regexp_replace(def, '\]\)\)\)\s*$', ', ''notify''::text])))');
    IF def IS NULL OR newdef = def THEN
        RAISE EXCEPTION 'cycle_audit_action_check has an unexpected shape: %', def;
    END IF;
    ALTER TABLE cycle_audit DROP CONSTRAINT cycle_audit_action_check;
    EXECUTE 'ALTER TABLE cycle_audit ADD CONSTRAINT cycle_audit_action_check ' || newdef;
END $$;
