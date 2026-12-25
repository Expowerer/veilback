-- Migration 0217 (rights around who sees a report). No BEGIN/COMMIT (the applier wraps the file).
--
-- 1. A list of peers is approved, and a deadline moved, by an administrator OF THIS CYCLE (HR keeps its right).
-- 2. A new 360 cycle is not launched without the decision about access.
-- 3. The person who approved that decision neither filled in the access page nor launches.
-- 4. Nobody writes themself in as the direct or second manager of a person whose directory manager they are not.
-- 5. A later change of the HR list, the recipients, the protected people or the managers clears the approval.

-- 1. ------------------------------------------------------------------------------------------------------------------
CREATE FUNCTION may_move_deadline(p_actor text, p_cycle uuid) RETURNS boolean LANGUAGE sql STABLE SECURITY DEFINER
    SET search_path = pg_catalog, public, pg_temp AS $$
    SELECT EXISTS (SELECT 1 FROM directory_grant g JOIN directory d ON d.person_key = g.person_key
                    WHERE lower(d.work_email) = lower(p_actor)
                      AND (g.scope = 'surveys_hr' OR (g.scope = 'surveys_admin' AND administers(p_actor, p_cycle))))
$$;
REVOKE ALL ON FUNCTION may_move_deadline(text, uuid) FROM PUBLIC;

DO $$
DECLARE
    pair record;
    def text;
    newdef text;
BEGIN
    FOR pair IN SELECT * FROM (VALUES
        ('move_deadline', 'may_move_deadline(p_actor)', 'may_move_deadline(p_actor, p_cycle)'),
        ('move_real_deadline', 'may_move_deadline(p_actor)', 'may_move_deadline(p_actor, p_cycle)'),
        ('approve_peer_list', 'me AND g.scope = ''surveys_admin'');',
         'me AND g.scope = ''surveys_admin'') AND administers(me, p_cycle);')) AS v(fn, old, new)
    LOOP
        SELECT pg_get_functiondef(p.oid) INTO def FROM pg_proc p
         WHERE p.proname = pair.fn AND p.pronamespace = 'public'::regnamespace;
        newdef := replace(def, pair.old, pair.new);
        IF def IS NULL OR newdef = def THEN
            RAISE EXCEPTION '% has an unexpected shape', pair.fn;
        END IF;
        EXECUTE newdef;
    END LOOP;
END $$;
DROP FUNCTION may_move_deadline(text);

-- 2. ------------------------------------------------------------------------------------------------------------------
-- The name sorts after `cycle_a_owner_rules`, so the flag is already in NEW. Not a definer function: `current_user` has to
-- be the role that writes (the app launches as `surveys_web`).
CREATE FUNCTION cycle_d_access_confirmed() RETURNS trigger LANGUAGE plpgsql
    SET search_path = pg_catalog, public, pg_temp AS $$
BEGIN
    IF current_user = 'surveys_web' AND OLD.status = 'draft' AND NEW.status = 'launched' AND NEW.kind = '360' AND NEW.owner_rules
       AND NEW.access_confirmed_at IS NULL THEN
        RAISE EXCEPTION 'who sees the reports is decided before the launch';
    END IF;
    RETURN NEW;
END $$;
REVOKE ALL ON FUNCTION cycle_d_access_confirmed() FROM PUBLIC;
CREATE TRIGGER cycle_d_access_confirmed BEFORE UPDATE OF status ON cycle
    FOR EACH ROW EXECUTE FUNCTION cycle_d_access_confirmed();

-- 3. ------------------------------------------------------------------------------------------------------------------
-- Everybody who wrote something on the access page of this cycle, as person keys.
CREATE FUNCTION access_filled_by(p_cycle uuid) RETURNS SETOF text LANGUAGE sql STABLE SECURITY DEFINER
    SET search_path = pg_catalog, public, pg_temp AS $$
    SELECT DISTINCT d.person_key FROM (
        SELECT access_confirmed_actor AS who FROM cycle WHERE id = p_cycle
        UNION SELECT added_by FROM cycle_hr_viewer WHERE cycle_id = p_cycle
        UNION SELECT added_by FROM report_recipient_named WHERE cycle_id = p_cycle
        UNION SELECT actor FROM cycle_audit WHERE cycle_id = p_cycle AND (detail LIKE 'HR list of the reports:%'
              OR detail LIKE 'approver of the access choice:%' OR detail LIKE 'named recipients about %'
              OR detail LIKE 'report recipients:%' OR detail LIKE 'protected people added by hand:%')) x
      JOIN directory d ON lower(d.work_email) = lower(x.who)
     WHERE d.person_key IS NOT NULL
$$;
REVOKE ALL ON FUNCTION access_filled_by(uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION access_filled_by(uuid) TO surveys_web;

-- The launch line of the journal is the one place where the database learns who launches.
CREATE FUNCTION cycle_launcher_not_approver() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER
    SET search_path = pg_catalog, public, pg_temp AS $$
BEGIN
    IF EXISTS (SELECT 1 FROM cycle c WHERE c.id = NEW.cycle_id AND c.owner_rules AND c.kind = '360'
                  AND (c.access_confirmed_person IN (SELECT d.person_key FROM directory d
                                                      WHERE lower(d.work_email) = lower(NEW.actor))
                       OR c.access_confirmed_person IN (SELECT access_filled_by(c.id)))) THEN
        RAISE EXCEPTION 'the approver of the access choice neither fills it in nor launches';
    END IF;
    RETURN NEW;
END $$;
REVOKE ALL ON FUNCTION cycle_launcher_not_approver() FROM PUBLIC;
CREATE TRIGGER cycle_launcher_not_approver BEFORE INSERT ON cycle_audit FOR EACH ROW
    WHEN (NEW.action = 'launch') EXECUTE FUNCTION cycle_launcher_not_approver();

-- 4. ------------------------------------------------------------------------------------------------------------------
-- True = `p_manager` is the person who acts, and the directory does not name them as the manager of `p_reviewee`.
CREATE FUNCTION names_self_as_manager(p_actor text, p_reviewee text, p_manager text) RETURNS boolean
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp AS $$
    WITH me AS (SELECT lower(p_actor) AS email
                UNION SELECT lower(o.work_email) FROM directory a JOIN directory o ON o.person_key = a.person_key
                       WHERE lower(a.work_email) = lower(p_actor))
    SELECT EXISTS (SELECT 1 FROM me WHERE me.email = lower(p_manager))
       AND NOT EXISTS (SELECT 1 FROM directory r JOIN me ON me.email = lower(r.manager_email)
                        WHERE lower(r.work_email) = lower(p_reviewee))
$$;
REVOKE ALL ON FUNCTION names_self_as_manager(text, text, text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION names_self_as_manager(text, text, text) TO surveys_web;

ALTER TABLE participant ADD COLUMN set_by text;  -- the signed-in address that wrote a manager row
CREATE OR REPLACE VIEW view_as.participant AS
    SELECT p.cycle_id, p.reviewee, p.reviewer, p.role, p.approved, p.nominated_by, false AS done, false AS declined,
           p.set_by
      FROM public.participant p;

-- Not a definer function: `current_user` has to be the role that writes. A manager the directory names needs no `set_by`.
CREATE FUNCTION participant_manager_not_self() RETURNS trigger LANGUAGE plpgsql
    SET search_path = pg_catalog, public, pg_temp AS $$
BEGIN
    IF current_user = 'surveys_web' AND NEW.role IN ('manager', 'manager2')
       AND NOT EXISTS (SELECT 1 FROM directory r WHERE lower(r.work_email) = lower(NEW.reviewee)
                          AND lower(r.manager_email) = lower(NEW.reviewer))
       AND (NEW.set_by IS NULL OR names_self_as_manager(NEW.set_by, NEW.reviewee, NEW.reviewer)) THEN
        RAISE EXCEPTION 'nobody writes themself in as a manager';
    END IF;
    RETURN NEW;
END $$;
REVOKE ALL ON FUNCTION participant_manager_not_self() FROM PUBLIC;
CREATE TRIGGER participant_manager_not_self BEFORE INSERT OR UPDATE OF reviewee, reviewer, role ON participant
    FOR EACH ROW EXECUTE FUNCTION participant_manager_not_self();

-- The same through the directory: nobody records themself as somebody's corrected manager.
CREATE FUNCTION manager_correction_not_self() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER
    SET search_path = pg_catalog, public, pg_temp AS $$
BEGIN
    IF EXISTS (SELECT 1 FROM directory d WHERE lower(d.work_email) = lower(NEW.set_by) AND d.person_key = NEW.manager_key) THEN
        RAISE EXCEPTION 'nobody writes themself in as a manager';
    END IF;
    RETURN NEW;
END $$;
REVOKE ALL ON FUNCTION manager_correction_not_self() FROM PUBLIC;
CREATE TRIGGER manager_correction_not_self BEFORE INSERT OR UPDATE OF manager_key, set_by ON manager_correction
    FOR EACH ROW EXECUTE FUNCTION manager_correction_not_self();

-- 5. ------------------------------------------------------------------------------------------------------------------
-- Not a definer function: only what the web app writes counts (the launch writes protected people of its own).
CREATE FUNCTION access_approval_cleared() RETURNS trigger LANGUAGE plpgsql
    SET search_path = pg_catalog, public, pg_temp AS $$
BEGIN
    IF current_user = 'surveys_web' THEN
        UPDATE cycle SET access_confirmed_by = NULL, access_confirmed_at = NULL, access_confirmed_person = NULL,
                         access_confirmed_actor = NULL
         WHERE id = CASE WHEN TG_OP = 'DELETE' THEN OLD.cycle_id ELSE NEW.cycle_id END
           AND status = 'draft' AND access_confirmed_at IS NOT NULL;
    END IF;
    RETURN NULL;
END $$;
REVOKE ALL ON FUNCTION access_approval_cleared() FROM PUBLIC;

CREATE TRIGGER access_approval_cleared AFTER INSERT OR DELETE ON cycle_hr_viewer
    FOR EACH ROW EXECUTE FUNCTION access_approval_cleared();
CREATE TRIGGER access_approval_cleared AFTER INSERT OR DELETE ON cycle_protected_person
    FOR EACH ROW EXECUTE FUNCTION access_approval_cleared();
CREATE TRIGGER access_approval_cleared AFTER INSERT OR DELETE ON report_recipient_named
    FOR EACH ROW EXECUTE FUNCTION access_approval_cleared();
CREATE TRIGGER access_approval_cleared AFTER INSERT OR DELETE ON manager_recipient_choice
    FOR EACH ROW EXECUTE FUNCTION access_approval_cleared();
CREATE TRIGGER access_approval_cleared_change AFTER UPDATE ON manager_recipient_choice FOR EACH ROW
    WHEN ((OLD.open_first, OLD.open_second) IS DISTINCT FROM (NEW.open_first, NEW.open_second))
    EXECUTE FUNCTION access_approval_cleared();
CREATE TRIGGER access_approval_cleared AFTER INSERT ON participant FOR EACH ROW
    WHEN (NEW.role IN ('manager', 'manager2')) EXECUTE FUNCTION access_approval_cleared();
CREATE TRIGGER access_approval_cleared_delete AFTER DELETE ON participant FOR EACH ROW
    WHEN (OLD.role IN ('manager', 'manager2')) EXECUTE FUNCTION access_approval_cleared();
CREATE TRIGGER access_approval_cleared_change AFTER UPDATE OF reviewee, reviewer, role ON participant FOR EACH ROW
    WHEN ((OLD.role IN ('manager', 'manager2') OR NEW.role IN ('manager', 'manager2'))
          AND (OLD.reviewee, OLD.reviewer, OLD.role) IS DISTINCT FROM (NEW.reviewee, NEW.reviewer, NEW.role))
    EXECUTE FUNCTION access_approval_cleared();
