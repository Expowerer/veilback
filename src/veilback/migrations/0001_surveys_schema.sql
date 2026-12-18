-- surveys database, migration 0001 (RULES D1, B3, B6, R2-R4).
-- A NEW, separate database (`surveys`), own roles, own schema_migrations. Nothing here touches the
-- primary app DB. Roles are NOLOGIN here; LOGIN + password is an ops step. No BEGIN/COMMIT (the
-- applier wraps the file in one transaction).
--
-- Anonymity by separation of privilege: the role that can see who got a ballot (issuance) can never
-- read a submission or a spent token, and the submit role can never read issuance/participant/directory.
-- `submission` has NO timestamp and NO serial/identity column, so row order and time leak nothing.

CREATE TABLE IF NOT EXISTS schema_migrations (
    filename   text PRIMARY KEY,
    applied_at timestamptz NOT NULL DEFAULT now()
);

DO $$ BEGIN
    IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'surveys_web') THEN
        CREATE ROLE surveys_web NOLOGIN;
    END IF;
    IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'surveys_submit') THEN
        CREATE ROLE surveys_submit NOLOGIN;
    END IF;
    IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'surveys_aggregate') THEN
        CREATE ROLE surveys_aggregate NOLOGIN;
    END IF;
    IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'surveys_sync') THEN
        CREATE ROLE surveys_sync NOLOGIN;
    END IF;
END $$;

-- Nothing by default: PUBLIC gets no database or schema privilege.
DO $$ BEGIN
    EXECUTE format('REVOKE ALL ON DATABASE %I FROM PUBLIC', current_database());
END $$;
REVOKE ALL ON SCHEMA public FROM PUBLIC;
GRANT USAGE ON SCHEMA public TO surveys_web, surveys_submit, surveys_aggregate, surveys_sync;
DO $$ BEGIN
    EXECUTE format('GRANT CONNECT ON DATABASE %I TO surveys_web, surveys_submit, surveys_aggregate, surveys_sync',
                   current_database());
END $$;

-- Cycle. R2-R4: the two visibility settings are locked when the cycle launches (trigger below).
CREATE TABLE cycle (
    id                  uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    name                text NOT NULL,
    status              text NOT NULL DEFAULT 'draft'
                        CHECK (status IN ('draft', 'launched', 'closed', 'released')),
    manager_report_view text NOT NULL DEFAULT 'summary'
                        CHECK (manager_report_view IN ('full', 'summary')),
    hr_sees_comments    boolean NOT NULL DEFAULT false,
    launched_at         timestamptz
);

CREATE FUNCTION cycle_lock_settings() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF OLD.status <> 'draft'
       AND (NEW.manager_report_view IS DISTINCT FROM OLD.manager_report_view
            OR NEW.hr_sees_comments IS DISTINCT FROM OLD.hr_sees_comments) THEN
        RAISE EXCEPTION 'cycle settings are locked once the cycle has launched (rule R4)';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER cycle_lock_settings BEFORE UPDATE ON cycle
    FOR EACH ROW EXECUTE FUNCTION cycle_lock_settings();

-- Per-cycle HPKE public key (answer encryption); the private half is never stored here.
CREATE TABLE cycle_key (
    cycle_id          uuid PRIMARY KEY REFERENCES cycle (id),
    hpke_public_key   bytea NOT NULL,
    hpke_fingerprint  text NOT NULL
);

-- Per cycle x role blind-signing key. The private key is ciphertext, encrypted by the app under the master key.
CREATE TABLE cycle_role_key (
    cycle_id             uuid NOT NULL REFERENCES cycle (id),
    role                 text NOT NULL CHECK (role IN ('self', 'manager', 'peer', 'report')),
    sign_public_key      bytea NOT NULL,
    sign_fingerprint     text NOT NULL,
    sign_private_key_enc bytea NOT NULL,
    PRIMARY KEY (cycle_id, role)
);

-- Public columns only: what the submit side may read (no private key ciphertext).
CREATE VIEW cycle_key_public AS
    SELECT cycle_id, NULL::text AS role, hpke_public_key AS public_key, hpke_fingerprint AS fingerprint
    FROM cycle_key
    UNION ALL
    SELECT cycle_id, role, sign_public_key, sign_fingerprint
    FROM cycle_role_key;

CREATE TABLE directory (
    work_email    text PRIMARY KEY,
    display_name  text NOT NULL,
    manager_email text,
    department    text
);

CREATE TABLE participant (
    cycle_id  uuid NOT NULL REFERENCES cycle (id),
    reviewee  text NOT NULL,
    reviewer  text NOT NULL,
    role      text NOT NULL CHECK (role IN ('self', 'manager', 'peer', 'report')),
    approved  boolean NOT NULL DEFAULT false,
    PRIMARY KEY (cycle_id, reviewee, reviewer, role)
);

-- Who was issued a ballot for whom. Rule D1: one ballot per cycle x reviewer x reviewee x role.
CREATE TABLE issuance (
    cycle_id  uuid NOT NULL REFERENCES cycle (id),
    reviewer  text NOT NULL,
    reviewee  text NOT NULL,
    role      text NOT NULL CHECK (role IN ('self', 'manager', 'peer', 'report')),
    issued_at timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT issuance_one_ballot UNIQUE (cycle_id, reviewer, reviewee, role)
);

-- Encrypted answers. No timestamp, no serial/identity column, no reviewer reference.
CREATE TABLE submission (
    id         uuid PRIMARY KEY,
    cycle_id   uuid NOT NULL REFERENCES cycle (id),
    reviewee   text NOT NULL,
    role       text NOT NULL CHECK (role IN ('self', 'manager', 'peer', 'report')),
    ciphertext bytea NOT NULL
);

-- Rule B3: hash of the finalized ballot message; spent once.
CREATE TABLE spent_token (
    cycle_id uuid NOT NULL REFERENCES cycle (id),
    token    bytea PRIMARY KEY
);

CREATE TABLE report (
    cycle_id        uuid NOT NULL REFERENCES cycle (id),
    reviewee        text NOT NULL,
    payload         jsonb NOT NULL,
    released_at     timestamptz,
    acknowledged_at timestamptz,
    PRIMARY KEY (cycle_id, reviewee)
);

CREATE TABLE published_counts (
    cycle_id  uuid PRIMARY KEY REFERENCES cycle (id),
    issued    integer NOT NULL DEFAULT 0,
    received  integer NOT NULL DEFAULT 0,
    destroyed integer NOT NULL DEFAULT 0
);

-- surveys_web: the web app's own role. Everything the app UI needs EXCEPT submission and spent_token
-- (no privilege at all on those two).
GRANT SELECT, INSERT, UPDATE ON cycle, participant, issuance, report, published_counts TO surveys_web;
GRANT SELECT ON directory, cycle_key, cycle_role_key TO surveys_web;
GRANT INSERT, UPDATE ON cycle_key, cycle_role_key TO surveys_web;

-- surveys_submit: INSERT only on submission + spent_token; public key material via the view only.
GRANT INSERT ON submission, spent_token TO surveys_submit;
GRANT SELECT ON cycle_key_public TO surveys_submit;

-- surveys_aggregate: reads and destroys submissions, writes reports and counts. Nothing on issuance/directory.
GRANT SELECT, DELETE ON submission TO surveys_aggregate;
GRANT INSERT ON report TO surveys_aggregate;
GRANT SELECT, UPDATE ON published_counts TO surveys_aggregate;

-- surveys_sync: the directory only.
GRANT SELECT, INSERT, UPDATE, DELETE ON directory TO surveys_sync;
