-- surveys database, migration 0064. No BEGIN/COMMIT (the applier wraps the file).
-- 1. The type of a 360 cycle (annual, half-year, quarterly, probation); NULL = not set, so existing cycles are untouched.
--    (`kind` is a different thing: 360 or pulse, 0053.)
-- 2. Two more reviewer selection modes (0049): 'manager' = the manager picks the colleagues; 'approver' = the worker
--    proposes and one appointed person (`peer_approver`, a lower-cased work e-mail) decides.
-- Both are chosen in draft and locked at launch (R4).

ALTER TABLE cycle ADD COLUMN cycle_type text
    CONSTRAINT cycle_cycle_type_check CHECK (cycle_type IN ('annual', 'half_year', 'quarterly', 'probation'));

ALTER TABLE cycle DROP CONSTRAINT cycle_reviewer_mode_check;
ALTER TABLE cycle ADD CONSTRAINT cycle_reviewer_mode_check
    CHECK (reviewer_mode IN ('employee', 'admin', 'manager', 'approver'));

ALTER TABLE cycle ADD COLUMN peer_approver text;
ALTER TABLE cycle ADD CONSTRAINT cycle_peer_approver_check
    CHECK (reviewer_mode <> 'approver' OR COALESCE(peer_approver, '') <> '');

-- The 0050 definition plus the two new columns. The only redefinition of this release: each one replaces the whole list.
CREATE OR REPLACE FUNCTION cycle_lock_settings() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF OLD.status <> 'draft'
       AND (NEW.manager_report_view IS DISTINCT FROM OLD.manager_report_view
            OR NEW.hr_sees_comments IS DISTINCT FROM OLD.hr_sees_comments
            OR NEW.ai_paraphrase IS DISTINCT FROM OLD.ai_paraphrase
            OR NEW.free_text IS DISTINCT FROM OLD.free_text
            OR NEW.reviewer_mode IS DISTINCT FROM OLD.reviewer_mode
            OR NEW.report_access_level IS DISTINCT FROM OLD.report_access_level
            OR NEW.cycle_type IS DISTINCT FROM OLD.cycle_type
            OR NEW.peer_approver IS DISTINCT FROM OLD.peer_approver) THEN
        RAISE EXCEPTION 'cycle settings are locked once the cycle has launched (rule R4)';
    END IF;
    RETURN NEW;
END $$;

-- 0061: the view-as view is re-expanded over the new columns.
CREATE OR REPLACE VIEW view_as.cycle AS SELECT * FROM public.cycle;
