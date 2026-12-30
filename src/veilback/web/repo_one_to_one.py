"""SQL of the 1-2-1 after a review (migration 0121). Runs as `surveys_web`, which only reads the tables: who may add a
link or confirm is decided inside the database functions, which also write the audit rows."""
from veilback.web.repo_report import ME, OPEN_REPORT, STILL_HERE


def relation(conn, email, cycle_id, reviewee) -> str | None:
    return conn.execute("SELECT one_to_one_relation(%s, %s, %s) AS r", (email, cycle_id, reviewee)).fetchone()["r"]


def add_link(conn, email, cycle_id, reviewee, link) -> bool:
    """False = not this person's manager with a checked report."""
    return conn.execute("SELECT one_to_one_link(%s, %s, %s, %s) AS ok", (email, cycle_id, reviewee, link)).fetchone()["ok"]


def confirm(conn, email, cycle_id, reviewee) -> bool:
    """False = not one's own opened report."""
    return conn.execute("SELECT one_to_one_confirm(%s, %s, %s) AS ok", (email, cycle_id, reviewee)).fetchone()["ok"]


# With the new rules (0205) a meeting starts when the report is opened; before, with HR's check mark.
SINCE = "CASE WHEN c.owner_rules THEN r.released_at ELSE r.checked_at END"


def cycle_rules(conn, cycle_id) -> bool:
    """Whether the cycle has the new rules (0190)."""
    row = conn.execute("SELECT owner_rules FROM cycle WHERE id = %s", (cycle_id,)).fetchone()
    return bool(row and row["owner_rules"])


def hr_reads_link(conn, cycle_id) -> bool:
    row = conn.execute("SELECT hr_meeting_link FROM cycle WHERE id = %s", (cycle_id,)).fetchone()
    return bool(row and row["hr_meeting_link"])


def has_manager(conn, cycle_id, reviewee) -> bool:
    """A manager of this report who can hold the meeting (0205): without one there is none."""
    return conn.execute(
        "SELECT 1 FROM report r JOIN cycle c ON c.id = r.cycle_id "
        "JOIN directory m ON one_to_one_leader(c.owner_rules, m.person_key, r.access_manager_person, r.access_manager2_person) "
        "WHERE r.cycle_id = %s AND lower(r.reviewee) = lower(%s) AND " + OPEN_REPORT + " LIMIT 1",
        (cycle_id, reviewee)).fetchone() is not None


def of_report(conn, cycle_id, reviewee) -> dict:
    row = conn.execute("SELECT link, link_at, confirmed_at FROM one_to_one WHERE cycle_id = %s AND lower(reviewee) = lower(%s)",
                       (cycle_id, reviewee)).fetchone()
    return row or {"link": None, "link_at": None, "confirmed_at": None}


def for_manager(conn, email) -> list[dict]:
    """The people this manager has a 1-2-1 with: every checked report they may open, newest cycle first."""
    return conn.execute(
        """SELECT r.cycle_id, c.name AS cycle_name, r.reviewee, r.link_key, h.display_name AS name, r.released_at IS NOT NULL AS opened,
                  o.link, o.link_at, o.confirmed_at, """ + SINCE + """ AS checked_at, n.sent_on
             FROM report r JOIN cycle c ON c.id = r.cycle_id
             JOIN directory h ON h.person_key = r.reviewee_person
             LEFT JOIN one_to_one o ON o.cycle_id = r.cycle_id AND o.reviewee = r.reviewee
             LEFT JOIN one_to_one_notice n ON n.cycle_id = r.cycle_id AND n.person_key = """ + ME + """
            WHERE c.report_check AND """ + SINCE + """ IS NOT NULL AND """ + ME + " IN (r.access_manager_person, r.access_manager2_person) AND NOT r.reviewee_left AND "
        # a named recipient who is not the manager reads the report and has no meeting to hold
        # with the new rules it is the direct manager's, the second's only without a direct one (0205)
        + "(NOT c.owner_rules OR one_to_one_leader(true, " + ME + ", r.access_manager_person, r.access_manager2_person)) AND "
        + STILL_HERE + " AND " + OPEN_REPORT + " ORDER BY c.launched_at DESC NULLS LAST, c.id, name",
        (email, email, email)).fetchall()


def for_cycle(conn, cycle_id) -> dict:
    """For HR: reviewee -> managers, the day of the letter (the later one of two managers), link and confirmation, for every
    checked report. `managers` None = no manager of the report can hold the meeting. With the new rules: every opened
    report. The link itself is None in a cycle whose managers were told that HR does not see it (0312)."""
    rows = conn.execute(
        """SELECT r.reviewee, CASE WHEN c.hr_meeting_link THEN o.link END AS link, o.link_at, o.confirmed_at,
                  """ + SINCE + """ AS checked_at, max(n.sent_on) AS sent_on,
                  string_agg(m.display_name, ', ' ORDER BY m.display_name) AS managers
             FROM report r JOIN cycle c ON c.id = r.cycle_id
             LEFT JOIN directory m ON one_to_one_leader(c.owner_rules, m.person_key, r.access_manager_person,
                                                        r.access_manager2_person)
             LEFT JOIN one_to_one o ON o.cycle_id = r.cycle_id AND o.reviewee = r.reviewee
             LEFT JOIN one_to_one_notice n ON n.cycle_id = r.cycle_id AND n.person_key = m.person_key
            WHERE r.cycle_id = %s AND c.report_check AND """ + SINCE + """ IS NOT NULL AND NOT r.reviewee_left
              AND """
        + STILL_HERE + " AND " + OPEN_REPORT + " GROUP BY r.reviewee, r.checked_at, r.released_at, c.owner_rules, c.hr_meeting_link, o.link, "
        "o.link_at, o.confirmed_at", (cycle_id,)).fetchall()
    return {r["reviewee"]: r for r in rows}
