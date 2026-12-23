-- Migration 0102: the unlock service may open REAL windows, signing each window key. No BEGIN/COMMIT (the applier wraps the
-- file). Off unless the service is started with SURVEYS_UNLOCK_REAL=1. Not independently reviewed.
--
-- unlock_service_key: the PUBLIC half of the service's signing key. Only the database owner writes it, so the web and the
-- job logins cannot swap it. Holders do not trust this row: they pin the fingerprint from outside the application.
CREATE TABLE unlock_service_key (
    one           boolean PRIMARY KEY DEFAULT true CHECK (one),
    public_key    bytea NOT NULL CHECK (octet_length(public_key) = 65),  -- uncompressed P-256 point
    registered_at timestamptz NOT NULL DEFAULT now()
);
GRANT SELECT ON unlock_service_key TO surveys_web, surveys_aggregate;

-- Heartbeat of a service that serves real windows, for the alarm on the opening page.
CREATE TABLE unlock_service_status (
    one       boolean PRIMARY KEY DEFAULT true CHECK (one),
    version   text NOT NULL CHECK (version ~ '^[A-Za-z0-9:._@/-]{1,100}$'),
    last_seen timestamptz NOT NULL DEFAULT now()
);
GRANT SELECT ON unlock_service_status TO surveys_web;
GRANT SELECT, INSERT, UPDATE ON unlock_service_status TO surveys_aggregate;

ALTER TABLE unlock_window ADD COLUMN worker_signature bytea
    CHECK (worker_signature IS NULL OR octet_length(worker_signature) = 64);
GRANT UPDATE (worker_signature) ON unlock_window TO surveys_aggregate;

-- U1a, second half: VACUUM FULL dropped the pre-reshuffle row versions of this cycle's answers.
CREATE TABLE cycle_vacuumed (
    cycle_id    uuid PRIMARY KEY REFERENCES cycle (id) ON DELETE CASCADE,
    vacuumed_at timestamptz NOT NULL DEFAULT now()
);
GRANT SELECT ON cycle_vacuumed TO surveys_web;
GRANT SELECT, INSERT ON cycle_vacuumed TO surveys_aggregate;

-- VACUUM FULL on this one table and nothing else (PostgreSQL 17+). Older servers have no such right: the owner runs
-- `unlock_service --vacuum <cycle>` instead, and the service waits for it.
DO $$
BEGIN
    IF current_setting('server_version_num')::int >= 170000 THEN
        EXECUTE 'GRANT MAINTAIN ON submission TO surveys_aggregate';
    END IF;
END $$;

-- The service reads the count of old row versions VACUUM reports, in English only, so it may set the message language of
-- its own session (PostgreSQL 15+). Only a superuser can give this right: where the applier cannot, a superuser runs the
-- GRANT by hand (operator guide); until then the service marks nothing on a server with another language.
-- The right belongs to the whole server: it is given once, and when two databases are set up at the same moment the
-- second one tries again ("tuple concurrently updated", or the row "already exists").
DO $$
BEGIN
    IF current_setting('server_version_num')::int >= 150000 THEN
        FOR i IN 1..50 LOOP
            EXIT WHEN has_parameter_privilege('surveys_aggregate', 'lc_messages', 'SET');
            BEGIN
                EXECUTE 'GRANT SET ON PARAMETER lc_messages TO surveys_aggregate';
                EXIT;
            EXCEPTION WHEN internal_error OR unique_violation THEN
                IF i = 50 THEN RAISE; END IF;
                PERFORM pg_sleep(0.1);
            END;
        END LOOP;
    END IF;
EXCEPTION WHEN insufficient_privilege THEN
    RAISE WARNING 'lc_messages was not granted to surveys_aggregate: a superuser must do it (operator guide)';
END $$;

-- The «window opened» mail to the key holders and the admin who opened it.
DO $$
DECLARE
    def text;
    newdef text;
BEGIN
    SELECT pg_get_constraintdef(oid) INTO def FROM pg_constraint
     WHERE conname = 'notify_outbox_kind_check' AND conrelid = 'notify_outbox'::regclass;
    newdef := regexp_replace(def, '\]\)\)\)\s*$', ', ''unlock_window''::text])))');
    IF def IS NULL OR newdef = def THEN
        RAISE EXCEPTION 'notify_outbox_kind_check has an unexpected shape: %', def;
    END IF;
    ALTER TABLE notify_outbox DROP CONSTRAINT notify_outbox_kind_check;
    EXECUTE 'ALTER TABLE notify_outbox ADD CONSTRAINT notify_outbox_kind_check ' || newdef;
END $$;
GRANT SELECT (id, cycle_id, status, opened_by, opened_at) ON unlock_window TO surveys_notify;
GRANT SELECT (cycle_id, person_key) ON cycle_holder TO surveys_notify;
