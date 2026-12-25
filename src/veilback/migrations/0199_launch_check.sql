-- Migration 0199 (launch check). No BEGIN/COMMIT (the applier wraps the file).
--
-- A real cycle with the new rules cannot be launched without its deadline. A test cycle is refused by the web app
-- (web/holders._launch). The other launch conditions of 0059 are unchanged apart from 0195.
DO $$
DECLARE
    def text;
    newdef text;
BEGIN
    SELECT pg_get_functiondef(p.oid) INTO def FROM pg_proc p
     WHERE p.proname = 'real_run_launch_check' AND p.pronamespace = 'public'::regnamespace;
    newdef := replace(def, 'WHEN c.ai_paraphrase THEN ''outside_ai''',
                      'WHEN c.ai_paraphrase THEN ''outside_ai''' || chr(10)
                      || '        WHEN c.owner_rules AND c.closes_at IS NULL THEN ''deadline''');
    IF def IS NULL OR newdef = def THEN
        RAISE EXCEPTION 'real_run_launch_check has an unexpected shape';
    END IF;
    EXECUTE newdef;
END $$;
