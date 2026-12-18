-- surveys database, migration 0003: what the relay (`surveys_submit`) may know beyond INSERT
-- (RULES G2, B3). No BEGIN/COMMIT (the applier wraps the file in one transaction).
--
-- surveys_submit stays unable to SELECT cycle, spent_token or any other table. It gets exactly:
--   * a view of the ids of launched cycles ("the cycle is launched", G2);
--   * a SECURITY DEFINER yes/no check "is this token already spent" so a browser retry can be
--     answered "already stored" (G2/B3) without any SELECT on spent_token. It leaks nothing a
--     holder of the finalized message does not already know (the token is a hash of it).

CREATE OR REPLACE VIEW cycle_launched AS
    SELECT id FROM cycle WHERE status = 'launched';

CREATE OR REPLACE FUNCTION relay_token_spent(p_token bytea) RETURNS boolean
    LANGUAGE sql STABLE SECURITY DEFINER SET search_path = public, pg_catalog AS $$
    SELECT EXISTS (SELECT 1 FROM spent_token WHERE token = p_token)
$$;

REVOKE ALL ON FUNCTION relay_token_spent(bytea) FROM PUBLIC;
GRANT SELECT ON cycle_launched TO surveys_submit;
GRANT EXECUTE ON FUNCTION relay_token_spent(bytea) TO surveys_submit;
