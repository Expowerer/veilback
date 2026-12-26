"""SQL of «Співробітники»: the directory copy with what an admin changed by hand (0151) and people who left. Runs as
`surveys_web`, which cannot write the copy itself: every change is one database function that checks it and writes the
audit row. No answer, ballot or form state is read."""

# The sign-in state is about people who were never asked to answer anything, and only while nothing collects answers. For
# anybody else «has never signed in» means «has not answered», and the turn to «joined» shows the moment they came; after the
# close it would say who is missing from the «n» of a report.
COLLECTING = "EXISTS (SELECT 1 FROM cycle c WHERE c.status = 'launched' AND c.trial_owner IS NULL)"
ASKED = ("(EXISTS (SELECT 1 FROM participant p JOIN cycle c ON c.id = p.cycle_id WHERE p.approved AND c.status <> 'draft' AND c.trial_owner IS NULL "
         "AND lower(p.reviewer) = lower({d}.work_email)) OR EXISTS (SELECT 1 FROM pulse_audience a JOIN cycle c ON c.id = a.cycle_id "
         "JOIN directory q ON q.person_key = a.person_key WHERE c.status <> 'draft' AND lower(q.work_email) = lower({d}.work_email)))")
SIGNED_IN = ("(EXISTS (SELECT 1 FROM person_identity i WHERE i.person_key = d.person_key) "
             "OR (EXISTS (SELECT 1 FROM sync_status s WHERE s.sync_type = 'directory') AND NOT EXISTS (SELECT 1 "
             "FROM directory_mismatch x WHERE x.reason = 'never_signed_in' AND lower(x.work_email) = lower(d.work_email))))")


def collecting(conn) -> bool:
    """A cycle collects answers now: before one, «never signed in» is no mismatch."""
    return bool(conn.execute("SELECT " + COLLECTING + " AS yes").fetchone()["yes"])


def people(conn):
    """Everybody in the directory. `access`: 'joined' | 'new' | 'listed' (= not said, see ASKED); `by_hand` = added here and not in the HR system
    yet; `corrected` = the manager was changed here, `source_manager` = who the HR system names."""
    return conn.execute(
        """SELECT d.display_name, lower(d.work_email) AS work_email, d.department, d.location, d.tenure_band,
                  coalesce(m.display_name, d.manager_email) AS manager, lower(d.manager_email) AS manager_email,
                  h.person_key IS NOT NULL AND h.joined_at IS NULL AS by_hand, h.joined_at IS NOT NULL AS was_by_hand,
                  x.person_key IS NOT NULL AS corrected, coalesce(sm.display_name, x.source_manager) AS source_manager,
                  x.manager_key IS NOT NULL AND cm.person_key IS NULL AS chosen_left,
                  CASE WHEN h.person_key IS NOT NULL AND h.joined_at IS NULL THEN 'new'
                       WHEN """ + COLLECTING + " OR " + ASKED.format(d="d") + """ THEN 'listed'
                       WHEN """ + SIGNED_IN + """ THEN 'joined' ELSE 'new' END AS access
             FROM directory d
             LEFT JOIN directory m ON lower(m.work_email) = lower(d.manager_email)
             LEFT JOIN manual_person h ON h.person_key = d.person_key
             LEFT JOIN manager_correction x ON x.person_key = d.person_key
             LEFT JOIN directory sm ON lower(sm.work_email) = lower(x.source_manager)
             LEFT JOIN directory cm ON cm.person_key = x.manager_key
            ORDER BY d.display_name, d.work_email""").fetchall()


def mismatches(conn):
    """The mismatch list of the last refresh; «has never signed in» under the same rule as `people`."""
    return conn.execute("SELECT x.work_email, x.display_name, x.reason FROM directory_mismatch x WHERE x.reason <> 'never_signed_in' "
                        "OR NOT (" + COLLECTING + " OR " + ASKED.format(d="x") + ") ORDER BY x.reason, x.display_name, x.work_email").fetchall()


def left(conn):
    return conn.execute("SELECT display_name, work_email, department, left_at FROM directory_left "
                        "ORDER BY left_at DESC, display_name").fetchall()


def correct_manager(conn, person, manager, actor) -> str:
    if conn.execute("SELECT 1 FROM directory a JOIN directory b ON b.person_key = a.person_key WHERE lower(a.work_email) = "
                    "lower(%s) AND lower(b.work_email) = lower(%s)", (actor, manager.strip())).fetchone():
        return "own"  # 0217: nobody writes themself in as somebody's manager
    return conn.execute("SELECT correct_manager(%s, %s, %s) AS code", (person, manager, actor)).fetchone()["code"]


def is_own_row(person, actor) -> bool:
    """0241: nobody corrects their own manager, nor undoes a correction of it; the database refuses both too."""
    return person.strip().lower() == actor.strip().lower()


def undo_correction(conn, person, actor) -> bool:
    return conn.execute("SELECT undo_manager_correction(%s, %s) AS ok", (person, actor)).fetchone()["ok"]


def add_person(conn, email, name, manager, actor) -> str:
    return conn.execute("SELECT add_manual_person(%s, %s, %s, %s) AS code", (email, name, manager, actor)).fetchone()["code"]


def remove_person(conn, email, actor) -> str:
    return conn.execute("SELECT remove_manual_person(%s, %s) AS code", (email, actor)).fetchone()["code"]
