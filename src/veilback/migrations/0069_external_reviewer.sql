-- Migration 0069. No BEGIN/COMMIT (the applier wraps the file).
--
-- Reviewers from outside the company (guests), test / dev run modes only (the web app refuses them in real mode).
-- A guest is one `participant` row with role 'peer' plus one row here: how they sign in (hashes only), consent and
-- revocation. No answer, ballot or "has answered" data is stored here.

CREATE TABLE external_reviewer (
    id                uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    cycle_id          uuid NOT NULL REFERENCES cycle (id),
    email             text NOT NULL CHECK (email = lower(email)),
    display_name      text NOT NULL,
    invited_by        text NOT NULL,
    invited_at        timestamptz NOT NULL DEFAULT now(),
    consent_at        timestamptz,
    token_hash        bytea NOT NULL UNIQUE,      -- SHA-256 of the mailed link's token
    pass_hash         bytea UNIQUE,               -- SHA-256 of the one-time test link shown to the inviting admin
    token_expires_at  timestamptz NOT NULL,
    revoked_at        timestamptz,
    code_hash         bytea,                      -- HMAC of the mailed one-time code
    code_expires_at   timestamptz,
    code_attempts     integer NOT NULL DEFAULT 0,
    code_sent_at      timestamptz,
    code_window_at    timestamptz,
    code_window_count integer NOT NULL DEFAULT 0,
    code_total        integer NOT NULL DEFAULT 0,
    UNIQUE (cycle_id, email)
);
GRANT SELECT, INSERT, UPDATE ON external_reviewer TO surveys_web;

-- A guest is invited (or invited again) only into a draft 360 cycle and is never a directory person.
CREATE FUNCTION external_reviewer_guard() RETURNS trigger LANGUAGE plpgsql
    SET search_path = pg_catalog, public, pg_temp AS $$
BEGIN
    IF TG_OP = 'UPDATE' THEN
        IF NEW.cycle_id <> OLD.cycle_id OR NEW.email <> OLD.email THEN
            RAISE EXCEPTION 'an invitation cannot be moved to another cycle or address';
        END IF;
        IF NOT (OLD.revoked_at IS NOT NULL AND NEW.revoked_at IS NULL) THEN
            RETURN NEW;
        END IF;
    END IF;
    IF NOT EXISTS (SELECT 1 FROM cycle c WHERE c.id = NEW.cycle_id AND c.status = 'draft' AND c.kind = '360') THEN
        RAISE EXCEPTION 'an outside reviewer is invited into a draft 360 cycle only';
    END IF;
    IF EXISTS (SELECT 1 FROM directory d WHERE lower(d.work_email) = NEW.email) THEN
        RAISE EXCEPTION 'a directory person is not an outside reviewer';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER external_reviewer_guard BEFORE INSERT OR UPDATE ON external_reviewer
    FOR EACH ROW EXECUTE FUNCTION external_reviewer_guard();

-- Real mode refuses guests: a cycle with an invitation that was not withdrawn never becomes a real one.
CREATE FUNCTION cycle_no_guests_when_real() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER
    SET search_path = pg_catalog, public, pg_temp AS $$
BEGIN
    IF EXISTS (SELECT 1 FROM external_reviewer e WHERE e.cycle_id = NEW.id AND e.revoked_at IS NULL) THEN
        RAISE EXCEPTION 'a cycle with outside reviewers cannot be launched as real';
    END IF;
    RETURN NEW;
END $$;
REVOKE ALL ON FUNCTION cycle_no_guests_when_real() FROM PUBLIC;
CREATE TRIGGER cycle_no_guests_when_real BEFORE UPDATE ON cycle
    FOR EACH ROW WHEN (NEW.real_run AND NOT OLD.real_run) EXECUTE FUNCTION cycle_no_guests_when_real();

-- No consent, no ballot; a withdrawn invitation gets none either.
CREATE FUNCTION issuance_guest_consent() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER
    SET search_path = pg_catalog, public, pg_temp AS $$
BEGIN
    IF EXISTS (SELECT 1 FROM external_reviewer e WHERE e.cycle_id = NEW.cycle_id AND e.email = lower(NEW.reviewer)
                AND (e.consent_at IS NULL OR e.revoked_at IS NOT NULL)) THEN
        RAISE EXCEPTION 'an outside reviewer gets a ballot only after consent and while invited';
    END IF;
    RETURN NEW;
END $$;
REVOKE ALL ON FUNCTION issuance_guest_consent() FROM PUBLIC;
CREATE TRIGGER issuance_guest_consent BEFORE INSERT ON issuance
    FOR EACH ROW EXECUTE FUNCTION issuance_guest_consent();

-- Mail: the existing outbox. `secret` is the link token or the one-time code until the mail has gone; the web role can
-- write it and never read it (0056 gave it SELECT on `status` only).
ALTER TABLE notify_outbox ADD COLUMN secret text;
ALTER TABLE notify_outbox DROP CONSTRAINT notify_outbox_kind_check;
ALTER TABLE notify_outbox ADD CONSTRAINT notify_outbox_kind_check CHECK (kind IN
    ('launched', 'deadline_near', 'closed', 'report_released', 'reminder_manual', 'guest_invite', 'guest_code'));
GRANT INSERT (kind, cycle_id, recipient, slot, secret) ON notify_outbox TO surveys_web;

-- The web role may queue guest mail only, and only to an invited address of that cycle.
CREATE FUNCTION notify_outbox_web_guard() RETURNS trigger LANGUAGE plpgsql
    SET search_path = pg_catalog, public, pg_temp AS $$
BEGIN
    IF current_user = 'surveys_web' AND NOT (NEW.kind IN ('guest_invite', 'guest_code') AND EXISTS (
            SELECT 1 FROM external_reviewer e WHERE e.cycle_id = NEW.cycle_id AND e.email = NEW.recipient
             AND e.revoked_at IS NULL)) THEN
        RAISE EXCEPTION 'the web role queues mail to invited outside reviewers only';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER notify_outbox_web_guard BEFORE INSERT ON notify_outbox
    FOR EACH ROW EXECUTE FUNCTION notify_outbox_web_guard();

-- Withdrawing an invitation removes its unsent and sent mail rows (so a later new invitation can be queued).
CREATE FUNCTION external_reviewer_revoked() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER
    SET search_path = pg_catalog, public, pg_temp AS $$
BEGIN
    DELETE FROM notify_outbox WHERE cycle_id = NEW.cycle_id AND recipient = NEW.email
       AND kind IN ('guest_invite', 'guest_code');
    RETURN NEW;
END $$;
REVOKE ALL ON FUNCTION external_reviewer_revoked() FROM PUBLIC;
CREATE TRIGGER external_reviewer_revoked AFTER UPDATE OF revoked_at ON external_reviewer
    FOR EACH ROW WHEN (NEW.revoked_at IS NOT NULL) EXECUTE FUNCTION external_reviewer_revoked();

GRANT SELECT (cycle_id, email, revoked_at) ON external_reviewer TO surveys_notify;

-- Retention (veilback.jobs.retention_purge, class `participation`).
GRANT SELECT (cycle_id, email, invited_at), DELETE ON external_reviewer TO surveys_retention;
GRANT SELECT (cycle_id, recipient, kind), DELETE ON notify_outbox TO surveys_retention;
GRANT SELECT (reviewer) ON issuance TO surveys_retention;
