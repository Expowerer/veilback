-- surveys database, migration 0004 (RULES J1-J5).
-- What the aggregate-and-destroy job needs beyond 0001, and nothing on issuance/directory/participant rows.
-- No BEGIN/COMMIT (the applier wraps the file in one transaction).

-- The cycle's form: question ids in display order (A7, J4). Web writes it, the job reads it.
CREATE TABLE cycle_question (
    cycle_id    uuid NOT NULL REFERENCES cycle (id),
    position    integer NOT NULL CHECK (position >= 1),
    question_id text NOT NULL,
    PRIMARY KEY (cycle_id, position),
    CONSTRAINT cycle_question_unique_id UNIQUE (cycle_id, question_id)
);
GRANT SELECT, INSERT, UPDATE ON cycle_question TO surveys_web;
GRANT SELECT ON cycle_question TO surveys_aggregate;

-- A3/J4: the number of ASSIGNED managers per cycle x reviewee, with no reviewer identity.
-- A plain view runs with its owner's rights, so the job needs no privilege on `participant`.
CREATE VIEW assigned_manager_count AS
    SELECT cycle_id, reviewee, count(*)::integer AS manager_count
    FROM participant
    WHERE role = 'manager'
    GROUP BY cycle_id, reviewee;
GRANT SELECT ON assigned_manager_count TO surveys_aggregate;

-- J5: the published counts also carry how many submissions were rejected (J3).
ALTER TABLE published_counts ADD COLUMN rejected integer NOT NULL DEFAULT 0;

-- J1/J2: only the columns the job needs to check the cycle status and the key fingerprint.
GRANT SELECT (id, status) ON cycle TO surveys_aggregate;
GRANT SELECT (cycle_id, hpke_fingerprint) ON cycle_key TO surveys_aggregate;

-- J5: the signing private keys are destroyed (set to NULL; the public keys stay for verification).
ALTER TABLE cycle_role_key ALTER COLUMN sign_private_key_enc DROP NOT NULL;
GRANT SELECT (cycle_id, role) ON cycle_role_key TO surveys_aggregate;
GRANT UPDATE (sign_private_key_enc) ON cycle_role_key TO surveys_aggregate;

-- J5: delete the spent tokens of a closed cycle. A WHERE clause would need SELECT on spent_token,
-- which the job must not have (0001), so this is a narrow definer function instead of a table grant.
CREATE FUNCTION destroy_cycle_spent_tokens(p_cycle uuid) RETURNS integer
    LANGUAGE plpgsql SECURITY DEFINER SET search_path = public, pg_temp AS $$
DECLARE
    n integer;
BEGIN
    IF NOT EXISTS (SELECT 1 FROM cycle WHERE id = p_cycle AND status = 'closed') THEN
        RAISE EXCEPTION 'spent tokens are destroyed only for a closed cycle (rule J1)';
    END IF;
    DELETE FROM spent_token WHERE cycle_id = p_cycle;
    GET DIAGNOSTICS n = ROW_COUNT;
    RETURN n;
END $$;
REVOKE ALL ON FUNCTION destroy_cycle_spent_tokens(uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION destroy_cycle_spent_tokens(uuid) TO surveys_aggregate;
