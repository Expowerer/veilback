-- surveys database, migration 0048. No BEGIN/COMMIT (the applier wraps the file).
-- Per-cycle option "free text": comment fields in the answer form and comment text in answers. Off by default and
-- locked at launch like the other cycle settings (R4). With it off, the answer form shows no comment fields and the
-- aggregate step refuses an answer that carries comment text. The AI paraphrase switch (0013) only matters when free
-- text is on. surveys_web already holds table-level SELECT/INSERT/UPDATE on cycle (0001).
--
-- The re-issue audit row (0036) already names only the HR operator, the role and "re-issue": no reviewer, no
-- reviewee. Nothing is changed there: the ballot_reissue marker itself must keep the assignment (it is the "once" rule
-- and the `r` of the group threshold).

ALTER TABLE cycle ADD COLUMN free_text boolean NOT NULL DEFAULT false;

GRANT SELECT (free_text) ON cycle TO surveys_aggregate;

CREATE OR REPLACE FUNCTION cycle_lock_settings() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF OLD.status <> 'draft'
       AND (NEW.manager_report_view IS DISTINCT FROM OLD.manager_report_view
            OR NEW.hr_sees_comments IS DISTINCT FROM OLD.hr_sees_comments
            OR NEW.ai_paraphrase IS DISTINCT FROM OLD.ai_paraphrase
            OR NEW.free_text IS DISTINCT FROM OLD.free_text) THEN
        RAISE EXCEPTION 'cycle settings are locked once the cycle has launched (rule R4)';
    END IF;
    RETURN NEW;
END $$;
