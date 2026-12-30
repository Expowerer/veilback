"""Surveys email sender. One pass: derive the due events from cycle state, queue them in
`notify_outbox`, send the pending rows through the host's Notifier port (`veilback/core/ports.py`). Connects as `surveys_notify`, which has no
privilege on answers, issuance or `participant.done`. Mode `off` (the default) does nothing at all: nothing is queued, so
turning mail on later never sends a backlog. The compose service loops this module every 5 minutes (like surveys-sync).

Anonymity: no submit path writes here; recipients are every approved participant (or the reviewee of a released
report). Only the two reminders are narrowed to people with an open form (0087), at the slot and again at send time;
they write no audit row and no printed number includes them, so nothing tells HR who or how many answered.
Reminders exist only for the slot and are deleted at close.
One person gets one reminder letter a day over all cycles; the row of `reminder_letter` (0140) is the lock."""
import os
import sys
from datetime import datetime, timedelta, timezone

if __name__ == "__main__":  # run as a file (`python veilback/jobs/x.py --help`): repo root on sys.path first
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from veilback.core import notify as n  # noqa: E402
from veilback.core import db_guard, schema_check, wiring  # noqa: E402
from veilback.core.one_to_one import another_letter, term  # noqa: E402
from veilback.jobs import report_followup  # noqa: E402

EVENT_WINDOW = timedelta(days=2)  # a launch / close / release older than this is never announced (X3)
BATCH = 200

# Outside reviewers (0069) get their own two mails only: the staff mails link to pages that refuse them.
PARTICIPANTS_SQL = ("SELECT DISTINCT p.reviewer AS email FROM participant p WHERE p.cycle_id = %s AND p.approved "
                    "AND NOT EXISTS (SELECT 1 FROM external_reviewer e WHERE e.cycle_id = p.cycle_id "
                    "AND e.email = lower(p.reviewer))")
# Reminders only: those with a form still to fill in. participant.done is read here and nowhere else in the sender.
OPEN_SQL = PARTICIPANTS_SQL + (" AND NOT p.done AND NOT p.declined"
                               " AND NOT form_cancelled(p.cycle_id, p.reviewee, p.reviewer, p.role)")
# Switch `small_groups`: how many are invited in each group of colleagues or direct reports this person answers in
GROUP_SIZES_SQL = (
    "SELECT (SELECT count(*) FROM participant m WHERE m.cycle_id = p.cycle_id AND lower(m.reviewee) = lower(p.reviewee) "
    "AND m.role = p.role AND m.approved) AS n FROM participant p WHERE p.cycle_id = %(c)s AND lower(p.reviewer) = %(r)s "
    "AND p.approved AND p.role IN ('peer', 'report') AND rule_on(%(c)s, 'small_groups')")


def _small_note(conn, row, lang) -> str:
    found = conn.execute(GROUP_SIZES_SQL, {"c": row["cycle_id"], "r": row["recipient"].lower()}).fetchall()
    return n.small_group_note([f["n"] for f in found], lang)


# (rows in the cycle, open ones) of one person; 0 rows = a pulse wave's audience, which has no done flag
OWN_FORMS_SQL = ("SELECT count(*) AS total, count(*) FILTER (WHERE approved AND NOT done AND NOT declined AND NOT form_cancelled(cycle_id, reviewee, reviewer, role)) AS open FROM participant "
                 "WHERE cycle_id = %s AND lower(reviewer) = %s")
# {} = a person key: added by hand (0151) and not in the HR system yet, so they cannot sign in and get no letter.
BY_HAND = "EXISTS (SELECT 1 FROM manual_person h WHERE h.person_key = {} AND h.joined_at IS NULL)"
# While access to a cycle's reports is closed (0270, the same rule as `web.repo_report.OPEN_REPORT`) no mail about them is
# sent. The archive alone holds nothing back. «Your report is available» is queued all the same, within EVENT_WINDOW of the publication, and held until the
# access is reopened, however late: a mail that was never queued would be lost.
CYCLE_ACCESS_CLOSED = "SELECT 1 FROM cycle ac WHERE ac.id = {}.cycle_id AND ac.access_closed_at IS NOT NULL"
REPORT_KINDS = (n.REPORT_RELEASED, n.REPORT_SHARED, n.REPORT_RECEIVED, *n.MANAGER_KINDS,
                n.REPORT_SELF_SHARED)
# A cancellation was ordered and not yet carried out (0076): the cycle reads "closed" but nobody is told it finished.
CANCEL_ASKED = "EXISTS (SELECT 1 FROM cycle_cancel_request q WHERE q.cycle_id = {}.cycle_id)"
# «Your report is available» goes to the PERSON recorded at release, at their address of today: nobody who left (then or
# since) and never a new owner of the old address. Only a published report has `released_at`.
RELEASED_SQL = ("SELECT r.cycle_id, r.released_at, lower(d.work_email) AS email FROM report r "
                "JOIN directory d ON d.person_key = r.reviewee_person "
                "WHERE r.released_at IS NOT NULL AND NOT r.reviewee_left")
# 0121: the reports a manager may open (0120: marked as checked by HR; collection is over by then), with the manager as a
# person at their address of today. `link_at` = the summary of the 1-2-1 is there; the link itself is not readable here.
# `checked_at` = from when the report is the manager's to talk about: HR's mark, with the new rules its opening (0205).
MANAGERS_SINCE = "CASE WHEN NOT c.owner_rules THEN r.checked_at WHEN c.report_check THEN r.released_at END"
MANAGERS_SQL = ("SELECT r.cycle_id, m.person_key, lower(m.work_email) AS email, " + MANAGERS_SINCE + " AS checked_at, "
                "o.link_at, c.owner_rules FROM report r JOIN cycle c ON c.id = r.cycle_id "
                "JOIN directory m ON m.person_key IN (r.access_manager_person, r.access_manager2_person) "
                "LEFT JOIN one_to_one o ON o.cycle_id = r.cycle_id AND o.reviewee = r.reviewee "
                "WHERE one_to_one_leader(c.owner_rules, m.person_key, r.access_manager_person, r.access_manager2_person) "
                "AND " + MANAGERS_SINCE + " IS NOT NULL AND NOT r.reviewee_left AND NOT " + BY_HAND.format("m.person_key") + " "
                "AND EXISTS (SELECT 1 FROM directory h WHERE h.person_key = r.reviewee_person) "
                "AND r.access_closed_at IS NULL "  # 0310: no letter and no 1-2-1 reminder about a closed report
                "AND NOT EXISTS (" + CYCLE_ACCESS_CLOSED.format("r") + ")")
# 0310: the two letters to the person about their own report are held while HR has it closed, as for a closed cycle.
OWN_CLOSED = ("EXISTS (SELECT 1 FROM report r JOIN directory d ON d.person_key = r.reviewee_person "
              "WHERE r.cycle_id = o.cycle_id AND lower(d.work_email) = o.recipient AND r.access_closed_at IS NOT NULL)")
LATE_WINDOW = timedelta(days=7)  # the one reminder goes out in the week after the term, else never (mail switched on later)
# 0102: an open unlock window of a real cycle: its key holders at their address of today, and whoever opened it.
WINDOWS_SQL = ("SELECT w.id, w.cycle_id, w.opened_by FROM unlock_window w JOIN cycle c ON c.id = w.cycle_id "
               "WHERE w.status = 'open' AND c.real_run AND w.opened_at > %s")
HOLDERS_SQL = ("SELECT lower(d.work_email) AS email FROM cycle_holder h JOIN directory d ON d.person_key = h.person_key "
               "WHERE h.cycle_id = %s")
# A pulse wave has no participant rows: its frozen audience (0078; audience only, never who took a ballot).
AUDIENCE_SQL = "SELECT email FROM pulse_mail_recipients(%s)"


# The person's saved language, read now; kept nowhere else (no outbox column, audit row or log line).
LANG_SQL = ("(SELECT l.lang FROM directory d JOIN person_language l ON l.person_key = d.person_key "
            "WHERE lower(d.work_email) = o.recipient LIMIT 1)")


def _queue(conn, kind, cycle_id, recipients, slot) -> int:
    """Insert the missing rows (the unique key makes a repeat a no-op); one audit row per batch with kind + count."""
    queued = 0
    with conn.transaction():
        for r in n.clean_recipients(recipients):
            queued += conn.execute(
                "INSERT INTO notify_outbox (kind, cycle_id, recipient, slot) SELECT %(k)s, %(c)s, %(r)s, %(s)s "
                # one reminder a day: the scheduled one and HR's own are different kinds of the same mail
                "WHERE NOT EXISTS (SELECT 1 FROM directory d WHERE lower(d.work_email) = %(r)s AND "
                + BY_HAND.format("d.person_key") + ") AND NOT (%(k)s = ANY(%(rem)s) AND EXISTS (SELECT 1 FROM notify_outbox o WHERE o.cycle_id = %(c)s "
                "AND o.recipient = %(r)s AND o.slot = %(s)s AND o.kind = ANY(%(rem)s))) "
                # 0218: the step behind this letter was taken while acting
                "AND NOT EXISTS (SELECT 1 FROM acted_mail a WHERE a.cycle_id = %(c)s AND a.kind = %(k)s) "
                "ON CONFLICT DO NOTHING",
                {"k": kind, "c": cycle_id, "r": r, "s": slot, "rem": list(n.REMINDER_KINDS)}).rowcount
        if queued and kind not in n.UNCOUNTED_KINDS:  # a reminder's count would say how many have not answered
            conn.execute("INSERT INTO cycle_audit (cycle_id, action, actor, detail) VALUES (%s, 'notify', 'surveys-notify', %s)",
                         (cycle_id, f"{kind}: {queued}"))
    return queued


def _all_participants(conn, cycle_id) -> list[str]:
    return [r["email"] for sql in (PARTICIPANTS_SQL, AUDIENCE_SQL) for r in conn.execute(sql, (cycle_id,)).fetchall()]


def _unfinished(conn, cycle_id) -> list[str]:
    return [r["email"] for sql in (OPEN_SQL, AUDIENCE_SQL) for r in conn.execute(sql, (cycle_id,)).fetchall()]


def _told_today(conn, cycle_id, now) -> set[str]:
    """Whose first "started" mail of this cycle is of today or goes out in this pass: people of a list of peers approved
    after the launch (0150), people added (0087). No reminder on top of it, as on the day of the launch itself."""
    return {r["email"] for r in conn.execute(
        "SELECT lower(a.recipient) AS email FROM notify_added a WHERE a.cycle_id = %(c)s AND a.processed_at IS NULL "
        "AND a.created_at >= %(since)s AND NOT EXISTS (SELECT 1 FROM notify_outbox o WHERE o.cycle_id = %(c)s "
        "AND o.kind = %(k)s AND o.recipient = lower(a.recipient)) "
        "UNION SELECT o.recipient FROM notify_outbox o WHERE o.cycle_id = %(c)s AND o.kind = %(k)s GROUP BY o.recipient "
        "HAVING (min(o.created_at) AT TIME ZONE 'Europe/Kyiv')::date = %(today)s",
        {"c": cycle_id, "k": n.LAUNCHED, "since": now - EVENT_WINDOW, "today": n.today_kyiv(now)}).fetchall()}


def _queue_added(conn, now) -> int:
    """Forms given out after the launch (0087, and a list of peers approved later, 0150). The first letter about a cycle is
    the "started" one; a later one says «one more form», and a person gets one letter a day per cycle: what came after
    today's letter waits for 10:00 of the next day. A real cycle whose code is not announced yet needs none: the launch mail
    goes to the list as it is then. Nor does a form that an earlier or a waiting letter covers already."""
    queued, today = 0, n.today_kyiv(now)
    for req in conn.execute("SELECT a.id, a.cycle_id, a.recipient, a.created_at, c.status, c.real_run, x.announced_at, "
                            "l.last_at, l.waits FROM notify_added a JOIN cycle c ON c.id = a.cycle_id "
                            "LEFT JOIN cycle_code_announced x ON x.cycle_id = c.id LEFT JOIN LATERAL ("
                            "SELECT max(o.created_at) AS last_at, bool_or(o.status = 'pending') AS waits FROM notify_outbox o "
                            "WHERE o.cycle_id = a.cycle_id AND o.recipient = a.recipient AND o.kind = %s) l ON true "
                            "WHERE a.processed_at IS NULL ORDER BY a.id", (n.LAUNCHED,)).fetchall():
        last = req["last_at"]
        due = (req["status"] == "launched" and now - req["created_at"] <= EVENT_WINDOW
               and not (req["real_run"] and req["announced_at"] is None)
               and not (last and (req["waits"] or last >= req["created_at"])))
        if due and last and (n.today_kyiv(last) == today or (
                n.today_kyiv(req["created_at"]) < today and not n.slot_is_due(n.slot_label(today), now))):
            continue
        if due:
            queued += _queue(conn, n.LAUNCHED, req["cycle_id"], [req["recipient"]],
                             f"added-{n.slot_label(today)}" if last else n.ONE_SHOT_SLOT)
        conn.execute("UPDATE notify_added SET processed_at = now() WHERE id = %s", (req["id"],))
    return queued


def _queue_stopped(conn, now) -> int:
    """0350: one letter to the people invited to a cycle two people stopped. Every other letter of it that still waits is
    dropped: it would invite to, or remind of, something that is over."""
    conn.execute("DELETE FROM notify_outbox o WHERE o.status = 'pending' AND o.kind <> %s AND EXISTS (SELECT 1 FROM "
                 "cycle_stop_request s WHERE s.cycle_id = o.cycle_id AND s.confirmed_at IS NOT NULL)", (n.CYCLE_STOPPED,))
    queued = 0
    for row in conn.execute("SELECT cycle_id FROM cycle_stop_request WHERE confirmed_at > %s", (now - EVENT_WINDOW,)).fetchall():
        people = [r["email"] for r in
                  conn.execute("SELECT cycle_stop_invited(%s) AS email", (row["cycle_id"],)).fetchall()]
        queued += _queue(conn, n.CYCLE_STOPPED, row["cycle_id"], people, n.ONE_SHOT_SLOT)
    return queued


def _queue_reopened(conn, now) -> int:
    """One mail per re-issued form (0098). The request is removed as it is queued."""
    queued = 0
    for req in conn.execute("SELECT r.id, r.cycle_id, r.recipient, r.created_at, c.status FROM notify_reopened r "
                            "JOIN cycle c ON c.id = r.cycle_id ORDER BY r.id").fetchall():
        with conn.transaction():
            if req["status"] == "launched" and now - req["created_at"] <= EVENT_WINDOW:
                queued += _queue(conn, n.REOPENED, req["cycle_id"], [req["recipient"]], f"reopened-{req['id']}")
            conn.execute("DELETE FROM notify_reopened WHERE id = %s", (req["id"],))
    return queued


def _queue_one_to_one(conn, now, out) -> None:
    """One letter per manager and cycle, when the first report they may open is marked. With the new rules every report
    opened after the last letter is announced by a later one (also one opened the same day); with the old rules one marked
    on a later day is. At most one a day. After the term of a report one reminder, only while its link is missing."""
    today = n.today_kyiv(now)
    managers, newest = {}, {}
    for m in conn.execute("SELECT x.cycle_id, x.person_key, x.email, x.checked_at, x.owner_rules, s.last_on, s.last_at "
                          "FROM (" + MANAGERS_SQL + ") x "
                          "LEFT JOIN one_to_one_notice s ON s.cycle_id = x.cycle_id AND s.person_key = x.person_key "
                          "WHERE x.checked_at > %s ORDER BY x.email", (now - LATE_WINDOW,)).fetchall():
        who = (m["cycle_id"], m["person_key"])
        newest[who] = max(newest.get(who, m["checked_at"]), m["checked_at"])
        recent = m["checked_at"] > now - EVENT_WINDOW
        if m["last_on"] is None:
            due = recent  # mail switched on later sends no backlog
        else:  # after a weekend the next letter is more than EVENT_WINDOW after the opening it announces
            watermark = m["last_at"] if m["owner_rules"] else None
            due = (watermark is not None or recent) and another_letter(m["last_on"], m["checked_at"], today, watermark)
        if due:
            managers.setdefault(who, m)
    for (cycle_id, key), m in managers.items():
        with conn.transaction():
            conn.execute("INSERT INTO one_to_one_notice (cycle_id, person_key, sent_on, last_on, last_at) "
                         "VALUES (%s, %s, %s, %s, %s) ON CONFLICT (cycle_id, person_key) "
                         "DO UPDATE SET last_on = excluded.last_on, last_at = excluded.last_at",
                         (cycle_id, key, today, today, newest[cycle_id, key]))
            out[n.ONE_TO_ONE] += _queue(conn, n.ONE_TO_ONE, cycle_id, [m["email"]],
                                        n.ONE_SHOT_SLOT if m["last_on"] is None else f"more-{n.slot_label(today)}")
    slot = n.slot_label(today)
    if not n.is_workday(today) or not n.slot_is_due(slot, now):
        return
    for (cycle_id, key), email in _late_managers(conn, today).items():
        with conn.transaction():
            conn.execute("UPDATE one_to_one_notice SET reminded_on = %s WHERE cycle_id = %s AND person_key = %s",
                         (today, cycle_id, key))
            out[n.ONE_TO_ONE_LATE] += _queue(conn, n.ONE_TO_ONE_LATE, cycle_id, [email], slot)


def _late_managers(conn, today, reminded=False) -> dict:
    """(cycle, person) -> address of the managers with a report whose term passed within LATE_WINDOW and whose link is
    missing. A report that was late at the last reminder does not count again, except with `reminded`."""
    out = {}
    for m in conn.execute("SELECT s.cycle_id, s.person_key, x.email, s.sent_on, s.reminded_on, x.checked_at "
                          "FROM one_to_one_notice s JOIN (" + MANAGERS_SQL + ") x ON x.cycle_id = s.cycle_id "
                          "AND x.person_key = s.person_key WHERE x.link_at IS NULL ORDER BY x.email").fetchall():
        due = term(m["sent_on"], m["checked_at"])
        if today - LATE_WINDOW <= due < today and (reminded or m["reminded_on"] is None or due >= m["reminded_on"]):
            out.setdefault((m["cycle_id"], m["person_key"]), m["email"])
    return out


def _still_for_manager(conn, row, now) -> bool:
    """Read again before sending: HR may have taken the mark back, the person or the manager may have left, the last late
    link may be there. A dropped letter does not count: a later mark sends a new one."""
    if row["kind"] == n.ONE_TO_ONE_LATE:
        return (row["cycle_id"], row["recipient"]) in {
            (cycle_id, email) for (cycle_id, _), email in _late_managers(conn, n.today_kyiv(now), True).items()}
    due = conn.execute("SELECT 1 FROM (" + MANAGERS_SQL + " AND r.cycle_id = %s) x WHERE x.email = %s LIMIT 1",
                       (row["cycle_id"], row["recipient"])).fetchone() is not None
    if not due:
        mine = ("s.cycle_id = %s AND s.person_key IN (SELECT d.person_key FROM directory d WHERE lower(d.work_email) = %s)")
        conn.execute("DELETE FROM one_to_one_notice s WHERE " + mine if row["slot"] == n.ONE_SHOT_SLOT else
                     "UPDATE one_to_one_notice s SET last_on = s.sent_on WHERE " + mine, (row["cycle_id"], row["recipient"]))
    return due


def _admins(conn, cycle_id) -> list[str]:
    """The administrators of this cycle (0207)."""
    return [r["email"] for r in conn.execute("SELECT email FROM cycle_admin_recipients(%s)", (cycle_id,)).fetchall()]


def _deciders(conn, cycle_id) -> list[str]:
    """Who approves a list of peers that waits after the launch (0185). A pulse wave has no lists."""
    return [r["email"] for r in conn.execute("SELECT email FROM peer_list_deciders(%s)", (cycle_id,)).fetchall()]


def _queue_lists(conn, now) -> tuple[int, int]:
    """0204: «choose your colleagues» once per cycle and person (once in the draft, once more for a list still empty after
    the launch); «approve the list» at most once a day per cycle and decider."""
    chosen = approved = 0
    for r in conn.execute("SELECT cycle_id, email, stage FROM peer_choice_waiting()").fetchall():
        chosen += _queue(conn, n.CHOOSE_PEERS, r["cycle_id"], [r["email"]],
                         n.ONE_SHOT_SLOT if r["stage"] == "draft" else "launched")
    for r in conn.execute("SELECT cycle_id, email FROM peer_approval_waiting(true)").fetchall():
        approved += _queue(conn, n.APPROVE_LIST, r["cycle_id"], [r["email"]], n.slot_label(n.today_kyiv(now)))
    for r in conn.execute("SELECT cycle_id, email FROM late_peer_waiting()").fetchall():  # 0260
        _queue(conn, n.LATE_WAIT, r["cycle_id"], [r["email"]], n.slot_label(n.today_kyiv(now)))
    for r in conn.execute("SELECT cycle_id, email, day FROM form_change_waiting()").fetchall():  # 0328
        _queue(conn, n.FORM_CHANGE_WAIT, r["cycle_id"], [r["email"]], n.slot_label(r["day"]))
    for r in conn.execute("SELECT cycle_id, email, day FROM form_reopened_waiting()").fetchall():  # 0328
        _queue(conn, n.FORM_REOPENED, r["cycle_id"], [r["email"]], n.slot_label(r["day"]))
    for r in conn.execute("SELECT cycle_id, email, day FROM cycle_stop_waiting()").fetchall():  # 0350
        _queue(conn, n.CYCLE_STOP_WAIT, r["cycle_id"], [r["email"]], n.slot_label(r["day"]))
    return chosen, approved


def _queue_low(conn, c, now) -> int:
    """The letter to the managers whose own team had sent 40 % of its forms or fewer at one of the two counts of 0203. It
    reads the list stored at the count (0321): nothing is counted here."""
    today = n.today_kyiv(now)
    if not n.slot_is_due(n.slot_label(today), now):
        return 0
    people = [r["email"] for r in conn.execute("SELECT email FROM low_participation_managers(%s, %s)", (c["id"], today)).fetchall()]
    return _queue(conn, n.LOW_PARTICIPATION, c["id"], people, n.slot_label(today))


def _due_slots(conn, c, started, now) -> list[str]:
    """The slots of a launched cycle's plan that are due now, counted from the deadline as it is now: a moved deadline
    moves them. The middle comes once (0140); the day after the deadline while the cycle is still open. With the new rules
    nothing is accepted after the deadline, so there is a «next day» only after a late extension
    (`core.notify.after_extension_slot`); an earlier one only moves the plan."""
    slots = set()
    if now < c["closes_at"]:
        new_plan = c["reminder_middle"] or c["reminder_after"]  # an older cycle also reminds on the day it started
        slots.update(n.reminder_slots(c["closes_at"], c["reminder_days"], started if new_plan else None))
        middle = n.middle_slot(started, c["closes_at"]) if c["reminder_middle"] and started else None
        if middle and n.slot_is_due(middle, now):
            conn.execute("INSERT INTO reminder_middle_done (cycle_id, slot) VALUES (%s, %s) ON CONFLICT DO NOTHING", (c["id"], middle))
            if conn.execute("SELECT 1 FROM reminder_middle_done WHERE cycle_id = %s AND slot = %s", (c["id"], middle)).fetchone():
                slots.add(middle)
        if c.get("owner_rules") and c["reminder_after"] and c.get("extended_from"):
            after = n.after_extension_slot(c["extended_from"], c.get("extended_at"))
            if after:
                slots.add(after)
    elif c["reminder_after"] and not c.get("owner_rules"):
        slots.add(n.after_slot(c["closes_at"]))
    return sorted(s for s in slots if n.slot_is_due(s, now))


def queue_events(conn, now, share_links=False) -> dict[str, int]:
    """Derive every due event from the cycle / report state and the manual requests. Returns {kind: rows queued}."""
    out = dict.fromkeys(n.KINDS, 0)
    for c in conn.execute("SELECT c.id, c.kind, c.status, c.closes_at, c.reminder_days, c.reminder_middle, c.reminder_after, "
                          "c.reminder_admins, c.launched_at, c.real_run, c.owner_rules, c.low_letter, c.extended_from, c.extended_at, a.announced_at, "
                          "EXISTS (SELECT 1 FROM cycle_cancel_request q WHERE q.cycle_id = c.id) AS cancelling "
                          "FROM cycle c LEFT JOIN cycle_code_announced a ON a.cycle_id = c.id "
                          "WHERE c.status <> 'draft'").fetchall():
        cid, closes = c["id"], c["closes_at"]
        # A real cycle's launch mail waits for «Код оголошено»: before it nobody can answer. Its window starts there.
        started = c["announced_at"] if c["real_run"] else c["launched_at"]
        waiting = c["real_run"] and c["announced_at"] is None  # the deadline reminders wait for it too
        if c["status"] == "launched" and started and now - started <= EVENT_WINDOW:
            out[n.LAUNCHED] += _queue(conn, n.LAUNCHED, cid, _all_participants(conn, cid), n.ONE_SHOT_SLOT)
            out[n.LISTS_WAIT] += _queue(conn, n.LISTS_WAIT, cid, _deciders(conn, cid), n.ONE_SHOT_SLOT)
        if c["status"] == "launched" and closes and not waiting:
            for slot in _due_slots(conn, c, started, now):
                people = _unfinished(conn, cid)
                if c["reminder_middle"] or c["reminder_after"]:  # an older cycle keeps its way
                    new = _told_today(conn, cid, now)
                    people = [p for p in people if p.lower() not in new]
                out[n.DEADLINE_NEAR] += _queue(conn, n.DEADLINE_NEAR, cid, people, slot)
                if c["reminder_admins"] and c["kind"] == "360":  # whether or not anybody is reminded: no letter would tell
                    out[n.REMINDER_ADMIN] += _queue(conn, n.REMINDER_ADMIN, cid, _admins(conn, cid), slot)
        if (c["status"] == "launched" and c.get("owner_rules") and c.get("low_letter") and closes and now < closes
                and not c.get("cancelling")):
            out[n.LOW_PARTICIPATION] += _queue_low(conn, c, now)
        if c["status"] in ("closed", "released") and not c.get("cancelling") and closes and timedelta(0) <= now - closes <= EVENT_WINDOW:
            out[n.CLOSED] += _queue(conn, n.CLOSED, cid, _all_participants(conn, cid), n.ONE_SHOT_SLOT)
    out[n.LAUNCHED] += _queue_added(conn, now)  # after the launch mails, so nobody gets both
    out[n.CYCLE_STOPPED] += _queue_stopped(conn, now)
    out[n.REOPENED] += _queue_reopened(conn, now)
    out[n.CHOOSE_PEERS], out[n.APPROVE_LIST] = _queue_lists(conn, now)
    # X10: HR's «Надіслати повідомлення про завершення» for a hand-closed cycle (or one without closes_at). Same key
    # (kind, cycle, recipient, 'once') as the automatic close mail, so the two can never both send.
    for req in conn.execute("SELECT r.cycle_id, c.status, " + CANCEL_ASKED.format("r") + " AS cancelling "
                            "FROM notify_close_request r JOIN cycle c ON c.id = r.cycle_id "
                            "WHERE r.processed_at IS NULL").fetchall():
        if req["status"] in ("closed", "released") and not req.get("cancelling"):
            out[n.CLOSED] += _queue(conn, n.CLOSED, req["cycle_id"], _all_participants(conn, req["cycle_id"]),
                                    n.ONE_SHOT_SLOT)
        conn.execute("UPDATE notify_close_request SET processed_at = now() WHERE cycle_id = %s", (req["cycle_id"],))
    for row in conn.execute("SELECT cycle_id, array_agg(email) AS people, released_at FROM (" + RELEASED_SQL +
                            " AND r.released_at > %s) x GROUP BY cycle_id, released_at", (now - EVENT_WINDOW,)).fetchall():
        out[n.REPORT_RELEASED] += _queue(conn, n.REPORT_RELEASED, row["cycle_id"], row["people"],
                                         row["released_at"].astimezone(timezone.utc).strftime("%Y%m%dT%H%M%S"))
    _queue_one_to_one(conn, now, out)
    out[n.FOLLOW_UP] += report_followup.queue(conn, now, _queue)  # 0296
    for row in conn.execute("SELECT cycle_id, email, released_at FROM named_report_recipients(%s)",
                            (now - EVENT_WINDOW,)).fetchall():
        out[n.REPORT_RECEIVED] += _queue(conn, n.REPORT_RECEIVED, row["cycle_id"], [row["email"]],
                                         row["released_at"].astimezone(timezone.utc).strftime("%Y%m%dT%H%M%S"))
    for row in conn.execute("SELECT id FROM cycle WHERE owner_rules AND kind = '360' AND status <> 'draft' "
                            "AND launched_at > %s", (now - EVENT_WINDOW,)).fetchall():
        if email := conn.execute("SELECT access_facts(%s) ->> 'approver_email' AS e", (row["id"],)).fetchone()["e"]:
            out[n.ACCESS_APPROVAL] += _queue(conn, n.ACCESS_APPROVAL, row["id"], [email], n.ONE_SHOT_SLOT)
    for row in conn.execute(SELF_SHARED_SQL + " WHERE l.created_at > %s", (now - EVENT_WINDOW,)).fetchall():  # 0300
        out[n.REPORT_SELF_SHARED] += _queue(conn, n.REPORT_SELF_SHARED, row["cycle_id"], [row["email"]],
                                            row["created_at"].astimezone(timezone.utc).strftime("%Y%m%dT%H%M%S"))
    # the manager shared a report: its person is told, at most once per cycle and Kyiv day, never whom it was shared with
    for row in conn.execute("SELECT cycle_id, reviewee, created_at FROM report_share "
                            "WHERE relation = 'manager' AND created_at > %s AND %s "
                            "AND NOT EXISTS (" + CYCLE_ACCESS_CLOSED.format("report_share") + ")",
                            (now - EVENT_WINDOW, bool(share_links))).fetchall():
        out[n.REPORT_SHARED] += _queue(conn, n.REPORT_SHARED, row["cycle_id"], [row["reviewee"]],
                                       n.slot_label(n.today_kyiv(row["created_at"])))
    for w in conn.execute(WINDOWS_SQL, (now - EVENT_WINDOW,)).fetchall():  # once per window (the slot is its id)
        people = [r["email"] for r in conn.execute(HOLDERS_SQL, (w["cycle_id"],)).fetchall()]
        out[n.UNLOCK_WINDOW] += _queue(conn, n.UNLOCK_WINDOW, w["cycle_id"], [*people, w["opened_by"]], str(w["id"]))
    for req in conn.execute("SELECT cycle_id, slot FROM notify_request WHERE processed_at IS NULL").fetchall():
        c = conn.execute("SELECT c.status, c.real_run, a.announced_at FROM cycle c LEFT JOIN cycle_code_announced a "
                         "ON a.cycle_id = c.id WHERE c.id = %s", (req["cycle_id"],)).fetchone()
        if n.slot_expired(req["slot"], now) or c["status"] != "launched":
            conn.execute("UPDATE notify_request SET processed_at = now() WHERE cycle_id = %s AND slot = %s",
                         (req["cycle_id"], req["slot"]))
        elif n.slot_is_due(req["slot"], now) and not (c["real_run"] and c["announced_at"] is None):  # else: stays queued
            out[n.REMINDER_MANUAL] += _queue(conn, n.REMINDER_MANUAL, req["cycle_id"],
                                             _unfinished(conn, req["cycle_id"]), req["slot"])
            conn.execute("UPDATE notify_request SET processed_at = now() WHERE cycle_id = %s AND slot = %s",
                         (req["cycle_id"], req["slot"]))
    return out


def tidy(conn, now) -> None:
    """Reminders are not kept past their slot day, and are deleted once the cycle is no longer launched (X8)."""
    conn.execute("UPDATE notify_outbox SET status = 'expired' WHERE status = 'pending' AND kind = ANY(%s) AND slot < %s",
                 (list(n.LETTER_KINDS), n.slot_label(n.today_kyiv(now))))
    conn.execute("DELETE FROM notify_outbox WHERE kind = ANY(%s) AND cycle_id IN (SELECT id FROM cycle WHERE status <> 'launched')",
                 (list(n.LETTER_KINDS),))
    conn.execute("DELETE FROM reminder_letter WHERE day < %s", (n.today_kyiv(now),))  # who was reminded is not kept
    # Guest mail: a code is worthless after its lifetime, and nothing is sent for a cycle that is over. The link token or
    # code leaves the row with the row.
    conn.execute("UPDATE notify_outbox SET status = 'expired', secret = NULL WHERE kind = %s AND status = 'pending' "
                 "AND created_at < %s", (n.GUEST_CODE, now - n.GUEST_CODE_LIFETIME))
    conn.execute("DELETE FROM notify_outbox WHERE kind = ANY(%s) AND cycle_id IN "
                 "(SELECT id FROM cycle WHERE status NOT IN ('draft', 'launched'))", (list(n.GUEST_KINDS),))
    conn.execute("DELETE FROM notify_outbox WHERE kind = %s AND status = 'pending' AND "  # queued before the request
                 + CANCEL_ASKED.format("notify_outbox"), (n.CLOSED,))
    conn.execute("DELETE FROM notify_added WHERE processed_at IS NOT NULL OR cycle_id IN "
                 "(SELECT id FROM cycle WHERE status <> 'launched')")
    conn.execute("SELECT pulse_mail_forget()")  # who was asked in a wave is not kept past its roster (0078)


def guest_link(app_url: str, token: str | None) -> str:
    """The mailed link under the app's `/app/` path, whether or not the configured home link ends with it."""
    base = app_url.rstrip("/")
    base = base if base.endswith("/app") else base + "/app"
    return f"{base}/guest/i#{token}" if token else base + "/"


def forms_link(app_url: str) -> str:
    """The reader's own list of forms: that block of the app home page."""
    return guest_link(app_url, None) + "#my-forms"


def admin_link(app_url: str) -> str:
    return guest_link(app_url, None) + "admin/progress"


def _payload(kind, recipient, subject, text, cycle_name, link) -> dict:
    return {"kind": kind, "template": kind, "recipient_email": recipient, "subject": subject, "text": text,
            "cycle_name": cycle_name, "link": link}


def _letter_parts(conn, now, recipient) -> tuple[list, list, list, list, str]:
    """The waiting reminders of one person, read again now: (row ids, own cycles, cycles told to an admin, cycles with
    few forms, language).
    A row whose person has finished, whose deadline passed or whose admin right ended is deleted: no trace in the queue."""
    ids, own, admin, low, lang = [], {}, {}, {}, "uk"
    for r in conn.execute(
            "SELECT o.id, o.kind, o.slot, o.attempts, o.cycle_id, c.name, c.closes_at, c.owner_rules, c.forms_together, c.kind AS cycle_kind, " + LANG_SQL + " AS lang "
            "FROM notify_outbox o JOIN cycle c ON c.id = o.cycle_id WHERE o.status = 'pending' AND o.recipient = %s "
            "AND o.kind = ANY(%s) ORDER BY c.closes_at NULLS LAST, c.name, o.id", (recipient, list(n.LETTER_KINDS))).fetchall():
        passed = r["closes_at"] is not None and r["closes_at"] <= now
        deadline = None if passed else r["closes_at"]
        lang = r["lang"] or "uk"
        if r["kind"] == n.LOW_PARTICIPATION:  # the stored word of the day: nothing about anybody's forms is read
            keep = not passed
            if keep:
                low[r["cycle_id"]] = r["name"]
        elif r["kind"] == n.REMINDER_ADMIN:
            keep = recipient in _admins(conn, r["cycle_id"])
            if keep:
                share = conn.execute("SELECT reminder_fill_range(%s) AS r", (r["cycle_id"],)).fetchone()["r"]
                waits = conn.execute("SELECT peer_lists_wait(%s) AS w", (r["cycle_id"],)).fetchone()["w"]
                admin[r["cycle_id"]] = {"name": r["name"], "range": share, "deadline": deadline, "lists_wait": waits,
                                        "no_rating": bool(r.get("owner_rules") and r.get("forms_together"))}
        else:
            forms = conn.execute(OWN_FORMS_SQL, (r["cycle_id"], recipient)).fetchone()
            # a reminder for a day up to the deadline is not sent after it; the one of the day after is
            late = passed and r["kind"] == n.DEADLINE_NEAR and r["slot"] <= n.slot_label(n.today_kyiv(r["closes_at"]))
            # with the new rules nothing can be sent after the deadline, so nothing asks for it
            keep = not (forms["total"] and not forms["open"]) and not late and not (passed and r.get("owner_rules"))
            if keep:
                own.setdefault(r["cycle_id"], {"kind": r["kind"], "name": r["name"], "open_forms": forms["open"] or None,
                                               "deadline": deadline, "passed": passed,
                                               "pulse": r.get("cycle_kind") == "pulse"})
        if keep:
            ids.append(r)
        else:
            conn.execute("DELETE FROM notify_outbox WHERE id = %s", (r["id"],))
    return ids, list(own.values()), list(admin.values()), list(low.values()), lang


def send_letters(conn, now, cfg, send, notifier) -> None:
    """One letter of the daily run (reminders, the word about few forms) per person and Kyiv day, over all cycles. The `reminder_letter` row is taken before anything is
    sent and given back only when nothing went out, so two passes at once cannot both send. Nothing is counted or
    printed per person: it would say how many have not finished."""
    today, failed = n.today_kyiv(now), False
    people = conn.execute(
        "SELECT DISTINCT o.recipient FROM notify_outbox o WHERE o.status = 'pending' AND o.kind = ANY(%s) AND NOT EXISTS "
        "(SELECT 1 FROM reminder_letter l WHERE l.recipient = o.recipient AND l.day = %s) ORDER BY o.recipient LIMIT %s",
        (list(n.LETTER_KINDS), today, BATCH)).fetchall()
    for recipient in [p["recipient"] for p in people]:
        if not conn.execute("INSERT INTO reminder_letter (recipient, day) VALUES (%s, %s) ON CONFLICT DO NOTHING",
                            (recipient, today)).rowcount:
            continue  # another pass has this person
        gone_out = False
        try:
            rows, own, admin, low, lang = _letter_parts(conn, now, recipient)
            if not rows:
                continue
            link, progress = forms_link(cfg["link"]), admin_link(cfg["link"])
            subject, text = n.render_letter(own, admin, link, progress, lang, low=low, home_link=cfg["link"])
            kind = own[0]["kind"] if own else n.REMINDER_ADMIN if admin else n.LOW_PARTICIPATION
            names = ", ".join(dict.fromkeys([c["name"] for c in (own or admin)] or low))
            payload = _payload(kind, recipient, subject, text, names, link if own else progress if admin else cfg["link"])
            if cfg.get("teams") and own:  # one call, one letter: the host's notifier adds the chat copy
                payload["channels"] = ["mail", "teams"]
            try:
                outcome = send(cfg["webhook_url"], payload, mode=cfg["mode"], allowlist=cfg["allowlist"],
                               shared_secret=cfg["secret"], dev_env=cfg["dev_env"])
            except notifier.blocked_errors:
                continue
            except notifier.send_errors as e:
                for r in rows:
                    conn.execute("UPDATE notify_outbox SET status = %s, attempts = attempts + 1 WHERE id = %s",
                                 (n.retry_status(r["kind"], r["attempts"] + 1, r["slot"], now), r["id"]))
                if not failed:  # said once a pass: a line per mail would count them
                    failed = True
                    print(f"notify_sender: a reminder could not be sent: {e}")
                continue
            gone_out = True
            if outcome.status in ("sent", "dropped_dev"):
                conn.execute("UPDATE notify_outbox SET status = %s, attempts = attempts + 1, "
                             "sent_at = CASE WHEN %s THEN now() END WHERE id = ANY(%s)",
                             (outcome.status, outcome.status == "sent", [r["id"] for r in rows]))
        finally:
            if not gone_out:
                conn.execute("DELETE FROM reminder_letter WHERE recipient = %s AND day = %s", (recipient, today))


SELF_SHARED_SQL = ("SELECT l.cycle_id, l.created_at, lower(d.work_email) AS email FROM report_self_share_live l "
                   "JOIN directory d ON d.person_key = l.recipient_person")


def _still_due(conn, row, now) -> bool:
    """The letters of 0203-0205, read again before they go: the list was entered or approved meanwhile, the deadline
    passed, the named recipient or the person left."""
    kind, key = row["kind"], (row["cycle_id"], row["recipient"])
    sql = {n.CHOOSE_PEERS: ("SELECT 1 FROM peer_choice_waiting() WHERE cycle_id = %s AND email = %s", key),
           n.APPROVE_LIST: ("SELECT 1 FROM peer_approval_waiting(false) WHERE cycle_id = %s AND email = %s", key),
           n.FORM_CHANGE_WAIT: ("SELECT 1 FROM form_change_waiting() WHERE cycle_id = %s AND email = %s", key),
           n.FORM_REOPENED: ("SELECT 1 FROM form_reopened_waiting() WHERE cycle_id = %s AND email = %s", key),
           n.CYCLE_STOP_WAIT: ("SELECT 1 FROM cycle_stop_waiting() WHERE cycle_id = %s AND email = %s", key),
           n.REPORT_RECEIVED: ("SELECT 1 FROM named_report_recipients('-infinity') WHERE cycle_id = %s AND email = %s", key),
           n.REPORT_SELF_SHARED: ("SELECT 1 FROM (" + SELF_SHARED_SQL + ") x WHERE cycle_id = %s AND email = %s", key)}
    return kind not in sql or conn.execute(sql[kind][0] + " LIMIT 1", sql[kind][1]).fetchone() is not None


def send_problems(conn, cfg, send, notifier, counts) -> None:
    """0311: what people wrote about a problem with a report. The text goes from the database with the letter, or after
    five failed tries; the row stays two days for the limit."""
    for r in conn.execute("SELECT p.id, p.sender, p.recipient, p.body, p.attempts, c.name FROM report_problem p "
                          "JOIN cycle c ON c.id = p.cycle_id WHERE p.status = 'pending' ORDER BY p.id LIMIT %s",
                          (BATCH,)).fetchall():
        subject, text = n.render_problem(r["name"], r["sender"], r["body"])
        payload = _payload("problem_report", r["recipient"], subject, text, r["name"], cfg["link"])
        try:
            outcome = send(cfg["webhook_url"], payload, mode=cfg["mode"], allowlist=cfg["allowlist"],
                           shared_secret=cfg["secret"], dev_env=cfg["dev_env"])
        except notifier.blocked_errors:
            counts["blocked"] += 1
            continue
        except notifier.send_errors as e:
            status = "failed" if r["attempts"] + 1 >= 5 else "pending"
            conn.execute("UPDATE report_problem SET status = %s, attempts = attempts + 1, "
                         "body = CASE WHEN %s = 'pending' THEN body END WHERE id = %s", (status, status, r["id"]))
            counts["failed" if status == "failed" else "retry"] += 1
            print(f"notify_sender: send failed kind=problem_report try={r['attempts'] + 1}: {type(e).__name__}")
            continue
        if outcome.status in ("sent", "dropped_dev"):
            conn.execute("UPDATE report_problem SET status = %s, attempts = attempts + 1, body = NULL WHERE id = %s",
                         (outcome.status, r["id"]))
        counts[outcome.status] = counts.get(outcome.status, 0) + 1
    conn.execute("DELETE FROM report_problem WHERE status <> 'pending' AND at < now() - interval '2 days'")


def send_pending(conn, now, cfg, send=None) -> dict[str, int]:
    """Send the pending rows. A failed try counts; a dev process that has not opted n8n in leaves the row pending."""
    notifier = wiring.notifier()
    send = send or notifier.send
    counts = {"sent": 0, "dropped_dev": 0, "failed": 0, "retry": 0, "blocked": 0}
    rows = conn.execute(
        "SELECT o.id, o.cycle_id, o.kind, o.recipient, o.slot, o.attempts, o.secret, c.name, c.real_run, c.closes_at, "
        "c.owner_rules, c.forms_together, c.status AS cycle_status, c.kind AS cycle_kind, "
        "EXISTS (SELECT 1 FROM participant m WHERE m.cycle_id = o.cycle_id AND m.role = 'manager2') AS two_managers, "
        "c.owner_rules AND c.ack_enabled AS ask_confirm, "
        + LANG_SQL + " AS lang FROM notify_outbox o "
        "JOIN cycle c ON c.id = o.cycle_id WHERE o.status = 'pending' "
        # an outside reviewer's invitation waits for the launch, and for the approval of the list they are on (0150)
        "AND (o.kind <> %s OR (c.status = 'launched' AND EXISTS (SELECT 1 FROM participant g WHERE g.cycle_id = o.cycle_id "
        "AND lower(g.reviewer) = o.recipient AND g.approved))) "
        "AND (o.kind <> ALL(%s) OR NOT c.real_run) "
        "AND (o.kind <> ALL(%s) OR c.access_closed_at IS NULL) "
        "AND (o.kind <> ALL(%s) OR NOT " + OWN_CLOSED + ") "
        "AND o.kind <> ALL(%s) "  # reminders: send_letters
        "ORDER BY (o.kind = %s) DESC, o.id LIMIT %s",  # codes first: they expire
        (n.GUEST_INVITE, list(n.GUEST_KINDS), list(REPORT_KINDS), [n.REPORT_RELEASED, n.REPORT_SHARED], list(n.LETTER_KINDS), n.GUEST_CODE,
         BATCH)).fetchall()
    for r in rows:
        link = cfg["link"]
        if r["kind"] == n.REPORT_SHARED and not cfg.get("share_links"):  # links switched off since it was queued
            conn.execute("DELETE FROM notify_outbox WHERE id = %s", (r["id"],))
            continue
        if r["kind"] == n.REPORT_RELEASED and conn.execute(  # read again now: the person may have left since
                "SELECT 1 FROM (" + RELEASED_SQL + " AND r.cycle_id = %s) x WHERE email = %s LIMIT 1",
                (r["cycle_id"], r["recipient"])).fetchone() is None:
            conn.execute("DELETE FROM notify_outbox WHERE id = %s", (r["id"],))
            continue
        if r["kind"] in REPORT_KINDS and conn.execute(  # closed since this pass began: held, like the others
                "SELECT 1 FROM cycle c WHERE c.id = %s AND c.access_closed_at IS NOT NULL", (r["cycle_id"],)).fetchone():
            continue
        if not _still_due(conn, r, now):
            conn.execute("DELETE FROM notify_outbox WHERE id = %s", (r["id"],))
            continue
        if r["kind"] in (n.CHOOSE_PEERS, n.APPROVE_LIST):
            link = guest_link(link, None) + f"nominate?cycle={r['cycle_id']}"
        if r["kind"] == n.FORM_CHANGE_WAIT:
            link = guest_link(link, None) + f"form-changes?cycle={r['cycle_id']}"
        if r["kind"] == n.FORM_REOPENED:
            link = guest_link(link, None) + "reviews"
        if r["kind"] == n.CYCLE_STOP_WAIT:
            link = guest_link(link, None) + "cycle-stop"
        if r["kind"] in n.MANAGER_KINDS:
            if not _still_for_manager(conn, r, now):
                conn.execute("DELETE FROM notify_outbox WHERE id = %s", (r["id"],))
                continue
            link = guest_link(link, None) + "team#one-to-one"
        if r["kind"] == n.FOLLOW_UP:
            if not report_followup.still_waits(conn, r["cycle_id"], r["recipient"]):
                conn.execute("DELETE FROM notify_outbox WHERE id = %s", (r["id"],))
                continue
            link = guest_link(link, None) + "team#one-to-one"
        if r["kind"] == n.LATE_WAIT:
            if not conn.execute("SELECT 1 FROM late_peer_waiting() WHERE cycle_id = %s AND email = %s",
                                (r["cycle_id"], r["recipient"])).fetchone():  # decided meanwhile
                conn.execute("DELETE FROM notify_outbox WHERE id = %s", (r["id"],))
                continue
            link = guest_link(link, None) + f"nominate?cycle={r['cycle_id']}"
        if r["kind"] == n.LISTS_WAIT:
            if r["recipient"] not in _deciders(conn, r["cycle_id"]):  # approved meanwhile, or not theirs any more
                conn.execute("DELETE FROM notify_outbox WHERE id = %s", (r["id"],))
                continue
            link = guest_link(link, None) + f"nominate?cycle={r['cycle_id']}"
        if r["kind"] == n.REPORT_SELF_SHARED:
            link = guest_link(link, None) + "reports"
        if r["kind"] == n.REOPENED:  # read again now: sent again already, or the deadline passed
            forms = conn.execute(OWN_FORMS_SQL, (r["cycle_id"], r["recipient"])).fetchone()
            if (forms["total"] and not forms["open"]) or (r["closes_at"] is not None and r["closes_at"] <= now):
                conn.execute("DELETE FROM notify_outbox WHERE id = %s", (r["id"],))
                continue
            link = forms_link(link)
        comments = None
        if r["kind"] in (n.LAUNCHED, n.GUEST_INVITE):  # 0333: told before anybody writes
            found = conn.execute("SELECT summary, kept_until FROM comment_notice(%s)", (r["cycle_id"],)).fetchone()
            comments = found and (found["summary"], found["kept_until"])
        if r["kind"] in n.GUEST_KINDS:
            link = guest_link(link, r["secret"] if r["kind"] == n.GUEST_INVITE else None)
            subject, text = n.render_guest(r["kind"], r["name"], link, r["secret"])
            if r["kind"] == n.GUEST_INVITE:  # one mail in two languages
                text += n.comments_note(comments) + n.comments_note(comments, "en")
                text += _small_note(conn, r, "uk") + _small_note(conn, r, "en")
        else:
            ahead = r["kind"] == n.LAUNCHED and r["closes_at"] is not None and r["closes_at"] > now
            subject, text = n.render(r["kind"], r["name"], link, r["real_run"], cfg.get("announce_place", ""), comments=comments,
                                     deadline=r["closes_at"] if ahead else None, lang=r["lang"] or "uk", two_managers=r["two_managers"],
                                     later=n.is_later(r["kind"], r["slot"]), owner_rules=r.get("owner_rules", False),
                                     confirm=r["ask_confirm"], forms_link=forms_link(cfg["link"]), pulse=r.get("cycle_kind") == "pulse",
                                     # a draft gets the new rules when it is launched, so its letters speak of them
                                     together=bool(r["forms_together"] and (r["owner_rules"] or r["cycle_status"] == "draft")))
            if r["kind"] == n.LAUNCHED:  # told before the first question, in the letter too
                text += _small_note(conn, r, r["lang"] or "uk")
            if r["kind"] == n.ACCESS_APPROVAL:
                facts = conn.execute("SELECT access_facts(%s) AS f", (r["cycle_id"],)).fetchone()["f"]
                text = f"{text}\n\n{n.access_lines(facts, r['lang'] or 'uk')}"
        payload = _payload(r["kind"], r["recipient"], subject, text, r["name"], link)
        try:
            outcome = send(cfg["webhook_url"], payload, mode=cfg["mode"], allowlist=cfg["allowlist"],
                           shared_secret=cfg["secret"], dev_env=cfg["dev_env"])
        except notifier.blocked_errors:
            counts["blocked"] += 1
            continue
        except notifier.send_errors as e:
            status = n.retry_status(r["kind"], r["attempts"] + 1, r["slot"], now)
            conn.execute("UPDATE notify_outbox SET status = %s, attempts = attempts + 1, "
                         "secret = CASE WHEN %s = 'pending' THEN secret END WHERE id = %s", (status, status, r["id"]))
            counts["failed" if status == "failed" else "retry"] += 1
            print(f"notify_sender: send failed kind={r['kind']} try={r['attempts'] + 1}: {e}")
            continue
        if outcome.status == "sent":
            conn.execute("UPDATE notify_outbox SET status = 'sent', attempts = attempts + 1, sent_at = now(), "
                         "secret = NULL WHERE id = %s", (r["id"],))
        elif outcome.status == "dropped_dev":
            conn.execute("UPDATE notify_outbox SET status = 'dropped_dev', secret = NULL WHERE id = %s", (r["id"],))
        counts[outcome.status] = counts.get(outcome.status, 0) + 1
    send_letters(conn, now, cfg, send, notifier)
    send_problems(conn, cfg, send, notifier, counts)
    # a re-issue mail leaves no row once it is sent, dropped or given up: nobody later reads whose form was opened again
    conn.execute("DELETE FROM notify_outbox WHERE kind = %s AND status <> 'pending'", (n.REOPENED,))
    return counts


def config_from_env(env=os.environ) -> dict:
    notifier = wiring.notifier()
    mode = (env.get("SURVEYS_NOTIFY_MODE") or "off").strip().lower()
    if mode not in notifier.modes:
        raise RuntimeError(f"SURVEYS_NOTIFY_MODE must be one of {notifier.modes}")
    cfg = {"mode": mode, "webhook_url": env.get("SURVEYS_NOTIFY_WEBHOOK_URL") or None,
           "secret": env.get("SURVEYS_NOTIFY_WEBHOOK_SECRET") or None, "link": (env.get("SURVEYS_NOTIFY_APP_URL") or "").strip(),
           "allowlist": n.parse_allowlist(env.get("SURVEYS_NOTIFY_ALLOWLIST")),
           "announce_place": (env.get("SURVEYS_ANNOUNCE_PLACE") or "").strip(),  # the web app's setting, read here too
           "teams": (env.get("SURVEYS_NOTIFY_TEAMS") or "").strip() == "1",
           "share_links": env.get("SURVEYS_SHARE_LINKS") == "1",  # the web app's setting, read here too
           "dev_env": notifier.dev_env()}  # X9: a dev process forces live down to allowlist
    if mode != "off" and not cfg["link"]:
        raise RuntimeError("SURVEYS_NOTIFY_APP_URL (the surveys home link in the mail) is required unless mode is off")
    return cfg


PROD_DB_NAME = "surveys"


def mode_for_database(mode: str, db_name: str | None) -> str:
    """`live` is allowed only on the prod surveys database. Any other DB name (a dev copy, a restore, a
    typo'd URL) forces live down to allowlist, whatever the host's environment setting says. Other modes pass through unchanged."""
    return "allowlist" if mode == "live" and db_name != PROD_DB_NAME else mode


def refresh_warnings(conn) -> None:
    """0105, 0180: HR's «too few answers» sentence and the range of sent forms. The database decides when (once a day after
    09:00 Kyiv) and what."""
    conn.execute("SELECT refresh_answers_warnings()")
    conn.execute("SELECT refresh_fill_ranges()")


def run_pass(conn, now, cfg, send=None) -> dict:
    refresh_warnings(conn)
    tidy(conn, now)
    queued = queue_events(conn, now, cfg.get("share_links", False))
    return {"queued": queued, "sent": send_pending(conn, now, cfg, send)}


def main() -> int:
    if any(a in ('-h', '--help') for a in sys.argv[1:]):
        print(__doc__)
        return 0
    import psycopg
    from psycopg.rows import dict_row
    cfg = config_from_env()
    if cfg["mode"] == "off":
        if os.environ.get("SURVEYS_NOTIFY_DATABASE_URL"):  # the daily warning does not depend on mail
            with db_guard.connect(os.environ["SURVEYS_NOTIFY_DATABASE_URL"], autocommit=True) as conn:
                schema_check.check(conn)
                refresh_warnings(conn)
        print("notify_sender: mode off, nothing queued, nothing sent")
        return 0
    with db_guard.connect(os.environ["SURVEYS_NOTIFY_DATABASE_URL"], row_factory=dict_row, autocommit=True) as conn:
        who = conn.execute("SELECT current_user AS u").fetchone()["u"]
        if who != "surveys_notify":
            raise RuntimeError(f"the notify sender must connect as surveys_notify, not {who!r}")
        schema_check.check(conn)
        db_name = conn.execute("SELECT current_database() AS d").fetchone()["d"]
        if mode_for_database(cfg["mode"], db_name) != cfg["mode"]:
            print(f"notify_sender: mode live refused on database {db_name!r} (only {PROD_DB_NAME!r}); using allowlist")
            cfg["mode"] = "allowlist"
        res = run_pass(conn, datetime.now(timezone.utc), cfg)
    queued = {k: v for k, v in res["queued"].items() if k not in n.UNCOUNTED_KINDS}  # how many are unfinished: not logged
    print(f"notify_sender: mode={cfg['mode']} queued={queued} sent={res['sent']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
