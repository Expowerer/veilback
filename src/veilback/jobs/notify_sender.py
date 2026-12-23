"""Surveys email sender. One pass: derive the due events from cycle state, queue them in
`notify_outbox`, send the pending rows through the host's Notifier port (`veilback/core/ports.py`). Connects as `surveys_notify`, which has no
privilege on answers, issuance or `participant.done`. Mode `off` (the default) does nothing at all: nothing is queued, so
turning mail on later never sends a backlog. The compose service loops this module every 5 minutes (like surveys-sync).

Anonymity: no submit path writes here; recipients are every approved participant (or the reviewee of a released
report). Only the two reminders are narrowed to people with an open form (0087), at the slot and again at send time;
they write no audit row and no printed number includes them, so nothing tells HR who or how many answered.
Reminders exist only for the slot and are deleted at close."""
import os
import sys
from datetime import datetime, timedelta, timezone

if __name__ == "__main__":  # run as a file (`python veilback/jobs/x.py --help`): repo root on sys.path first
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from veilback.core import notify as n  # noqa: E402
from veilback.core import db_guard, wiring  # noqa: E402

EVENT_WINDOW = timedelta(days=2)  # a launch / close / release older than this is never announced (X3)
BATCH = 200

# Outside reviewers (0069) get their own two mails only: the staff mails link to pages that refuse them.
PARTICIPANTS_SQL = ("SELECT DISTINCT p.reviewer AS email FROM participant p WHERE p.cycle_id = %s AND p.approved "
                    "AND NOT EXISTS (SELECT 1 FROM external_reviewer e WHERE e.cycle_id = p.cycle_id "
                    "AND e.email = lower(p.reviewer))")
# Reminders only: those with a form still to fill in. participant.done is read here and nowhere else in the sender.
OPEN_SQL = PARTICIPANTS_SQL + " AND NOT p.done AND NOT p.declined"
# (rows in the cycle, open ones) of one person; 0 rows = a pulse wave's audience, which has no done flag
OWN_FORMS_SQL = ("SELECT count(*) AS total, count(*) FILTER (WHERE approved AND NOT done AND NOT declined) AS open FROM participant "
                 "WHERE cycle_id = %s AND lower(reviewer) = %s")
# «Your report is available» goes to the PERSON recorded at release, at their address of today: nobody who left (then or
# since) and never a new owner of the old address. Only a published report has `released_at`.
RELEASED_SQL = ("SELECT r.cycle_id, r.released_at, lower(d.work_email) AS email FROM report r "
                "JOIN directory d ON d.person_key = r.reviewee_person "
                "WHERE r.released_at IS NOT NULL AND NOT r.reviewee_left")
# 0102: an open unlock window of a real cycle: its key holders at their address of today, and whoever opened it.
WINDOWS_SQL = ("SELECT w.id, w.cycle_id, w.opened_by FROM unlock_window w JOIN cycle c ON c.id = w.cycle_id "
               "WHERE w.status = 'open' AND c.real_run AND w.opened_at > %s")
HOLDERS_SQL = ("SELECT lower(d.work_email) AS email FROM cycle_holder h JOIN directory d ON d.person_key = h.person_key "
               "WHERE h.cycle_id = %s")
# A pulse wave has no participant rows: its frozen audience (0078; audience only, never who took a ballot).
AUDIENCE_SQL = "SELECT email FROM pulse_mail_recipients(%s)"


def _queue(conn, kind, cycle_id, recipients, slot) -> int:
    """Insert the missing rows (the unique key makes a repeat a no-op); one audit row per batch with kind + count."""
    queued = 0
    with conn.transaction():
        for r in n.clean_recipients(recipients):
            queued += conn.execute(
                "INSERT INTO notify_outbox (kind, cycle_id, recipient, slot) SELECT %(k)s, %(c)s, %(r)s, %(s)s "
                # one reminder a day: the scheduled one and HR's own are different kinds of the same mail
                "WHERE NOT (%(k)s = ANY(%(rem)s) AND EXISTS (SELECT 1 FROM notify_outbox o WHERE o.cycle_id = %(c)s "
                "AND o.recipient = %(r)s AND o.slot = %(s)s AND o.kind = ANY(%(rem)s))) ON CONFLICT DO NOTHING",
                {"k": kind, "c": cycle_id, "r": r, "s": slot, "rem": list(n.REMINDER_KINDS)}).rowcount
        if queued and kind not in n.UNCOUNTED_KINDS:  # a reminder's count would say how many have not answered
            conn.execute("INSERT INTO cycle_audit (cycle_id, action, actor, detail) VALUES (%s, 'notify', 'surveys-notify', %s)",
                         (cycle_id, f"{kind}: {queued}"))
    return queued


def _all_participants(conn, cycle_id) -> list[str]:
    return [r["email"] for sql in (PARTICIPANTS_SQL, AUDIENCE_SQL) for r in conn.execute(sql, (cycle_id,)).fetchall()]


def _unfinished(conn, cycle_id) -> list[str]:
    return [r["email"] for sql in (OPEN_SQL, AUDIENCE_SQL) for r in conn.execute(sql, (cycle_id,)).fetchall()]


def _queue_added(conn, now) -> int:
    """The invitation of people added after launch (0087): the normal "started" mail, once per addition. A real cycle
    whose code is not announced yet needs none: the launch mail goes to the list as it is then. Nor does a person whose
    launch mail is still waiting."""
    queued = 0
    for req in conn.execute("SELECT a.id, a.cycle_id, a.recipient, a.created_at, c.status, c.real_run, x.announced_at "
                            "FROM notify_added a JOIN cycle c ON c.id = a.cycle_id LEFT JOIN cycle_code_announced x "
                            "ON x.cycle_id = c.id WHERE a.processed_at IS NULL ORDER BY a.id").fetchall():
        covered = (req["real_run"] and req["announced_at"] is None) or conn.execute(
            "SELECT 1 FROM notify_outbox WHERE cycle_id = %s AND recipient = %s AND kind = %s AND status = 'pending'",
            (req["cycle_id"], req["recipient"], n.LAUNCHED)).fetchone() is not None
        if not covered and req["status"] == "launched" and now - req["created_at"] <= EVENT_WINDOW:
            queued += _queue(conn, n.LAUNCHED, req["cycle_id"], [req["recipient"]], f"added-{req['id']}")
        conn.execute("UPDATE notify_added SET processed_at = now() WHERE id = %s", (req["id"],))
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


def queue_events(conn, now, share_links=False) -> dict[str, int]:
    """Derive every due event from the cycle / report state and the manual requests. Returns {kind: rows queued}."""
    out = dict.fromkeys(n.KINDS, 0)
    for c in conn.execute("SELECT c.id, c.status, c.closes_at, c.reminder_days, c.launched_at, c.real_run, a.announced_at "
                          "FROM cycle c LEFT JOIN cycle_code_announced a ON a.cycle_id = c.id "
                          "WHERE c.status <> 'draft'").fetchall():
        cid, closes = c["id"], c["closes_at"]
        # A real cycle's launch mail waits for «Код оголошено»: before it nobody can answer. Its window starts there.
        started = c["announced_at"] if c["real_run"] else c["launched_at"]
        waiting = c["real_run"] and c["announced_at"] is None  # the deadline reminders wait for it too
        if c["status"] == "launched" and started and now - started <= EVENT_WINDOW:
            out[n.LAUNCHED] += _queue(conn, n.LAUNCHED, cid, _all_participants(conn, cid), n.ONE_SHOT_SLOT)
        if c["status"] == "launched" and closes and now < closes and not waiting:
            for slot in n.reminder_slots(closes, c["reminder_days"]):
                if n.slot_is_due(slot, now):
                    out[n.DEADLINE_NEAR] += _queue(conn, n.DEADLINE_NEAR, cid, _unfinished(conn, cid), slot)
        if c["status"] in ("closed", "released") and closes and timedelta(0) <= now - closes <= EVENT_WINDOW:
            out[n.CLOSED] += _queue(conn, n.CLOSED, cid, _all_participants(conn, cid), n.ONE_SHOT_SLOT)
    out[n.LAUNCHED] += _queue_added(conn, now)  # after the launch mails, so nobody gets both
    out[n.REOPENED] += _queue_reopened(conn, now)
    # X10: HR's «Надіслати повідомлення про завершення» for a hand-closed cycle (or one without closes_at). Same key
    # (kind, cycle, recipient, 'once') as the automatic close mail, so the two can never both send.
    for req in conn.execute("SELECT r.cycle_id, c.status FROM notify_close_request r JOIN cycle c ON c.id = r.cycle_id "
                            "WHERE r.processed_at IS NULL").fetchall():
        if req["status"] in ("closed", "released"):
            out[n.CLOSED] += _queue(conn, n.CLOSED, req["cycle_id"], _all_participants(conn, req["cycle_id"]),
                                    n.ONE_SHOT_SLOT)
        conn.execute("UPDATE notify_close_request SET processed_at = now() WHERE cycle_id = %s", (req["cycle_id"],))
    for row in conn.execute("SELECT cycle_id, array_agg(email) AS people, released_at FROM (" + RELEASED_SQL +
                            " AND r.released_at > %s) x GROUP BY cycle_id, released_at", (now - EVENT_WINDOW,)).fetchall():
        out[n.REPORT_RELEASED] += _queue(conn, n.REPORT_RELEASED, row["cycle_id"], row["people"],
                                         row["released_at"].astimezone(timezone.utc).strftime("%Y%m%dT%H%M%S"))
    # the manager shared a report: its person is told, at most once per cycle and Kyiv day, never whom it was shared with
    for row in conn.execute("SELECT cycle_id, reviewee, created_at FROM report_share "
                            "WHERE relation = 'manager' AND created_at > %s AND %s",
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
                 (list(n.REMINDER_KINDS), n.slot_label(n.today_kyiv(now))))
    conn.execute("DELETE FROM notify_outbox WHERE kind = ANY(%s) AND cycle_id IN (SELECT id FROM cycle WHERE status <> 'launched')",
                 (list(n.REMINDER_KINDS),))
    # Guest mail: a code is worthless after its lifetime, and nothing is sent for a cycle that is over. The link token or
    # code leaves the row with the row.
    conn.execute("UPDATE notify_outbox SET status = 'expired', secret = NULL WHERE kind = %s AND status = 'pending' "
                 "AND created_at < %s", (n.GUEST_CODE, now - n.GUEST_CODE_LIFETIME))
    conn.execute("DELETE FROM notify_outbox WHERE kind = ANY(%s) AND cycle_id IN "
                 "(SELECT id FROM cycle WHERE status NOT IN ('draft', 'launched'))", (list(n.GUEST_KINDS),))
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


def send_pending(conn, now, cfg, send=None) -> dict[str, int]:
    """Send the pending rows. A failed try counts; a dev process that has not opted n8n in leaves the row pending."""
    notifier = wiring.notifier()
    send = send or notifier.send
    counts = {"sent": 0, "dropped_dev": 0, "failed": 0, "retry": 0, "blocked": 0}
    rows = conn.execute(
        "SELECT o.id, o.cycle_id, o.kind, o.recipient, o.slot, o.attempts, o.secret, c.name, c.real_run, c.closes_at, "
        "EXISTS (SELECT 1 FROM participant m WHERE m.cycle_id = o.cycle_id AND m.role = 'manager2') AS two_managers, "
        # the person's saved language, read now; kept nowhere else (no outbox column, audit row or log line)
        "(SELECT l.lang FROM directory d JOIN person_language l ON l.person_key = d.person_key "
        "WHERE lower(d.work_email) = o.recipient LIMIT 1) AS lang FROM notify_outbox o "
        "JOIN cycle c ON c.id = o.cycle_id WHERE o.status = 'pending' "
        "AND (o.kind <> %s OR c.status = 'launched') "  # the invitation waits for the launch
        "AND (o.kind <> ALL(%s) OR NOT c.real_run) "
        "ORDER BY (o.kind = %s) DESC, o.id LIMIT %s",  # codes first: they expire
        (n.GUEST_INVITE, list(n.GUEST_KINDS), n.GUEST_CODE, BATCH)).fetchall()
    reminder_failed = False
    for r in rows:
        # no printed or returned number includes a reminder: it would say how many had not finished
        reminder = r["kind"] in n.REMINDER_KINDS
        link = cfg["link"]
        open_forms = deadline = None
        if r["kind"] == n.REPORT_SHARED and not cfg.get("share_links"):  # links switched off since it was queued
            conn.execute("DELETE FROM notify_outbox WHERE id = %s", (r["id"],))
            continue
        if r["kind"] == n.REPORT_RELEASED and conn.execute(  # read again now: the person may have left since
                "SELECT 1 FROM (" + RELEASED_SQL + " AND r.cycle_id = %s) x WHERE email = %s LIMIT 1",
                (r["cycle_id"], r["recipient"])).fetchone() is None:
            conn.execute("DELETE FROM notify_outbox WHERE id = %s", (r["id"],))
            continue
        if reminder:  # read again now: somebody may have finished, or the deadline moved
            forms = conn.execute(OWN_FORMS_SQL, (r["cycle_id"], r["recipient"])).fetchone()
            passed = r["closes_at"] is not None and r["closes_at"] <= now
            if (forms["total"] and not forms["open"]) or (passed and r["kind"] == n.DEADLINE_NEAR):
                conn.execute("DELETE FROM notify_outbox WHERE id = %s", (r["id"],))  # no trace in the queue
                continue
            open_forms = forms["open"] or None
            deadline = None if passed else r["closes_at"]
            link = forms_link(link)
        if r["kind"] == n.REOPENED:  # read again now: sent again already, or the deadline passed
            forms = conn.execute(OWN_FORMS_SQL, (r["cycle_id"], r["recipient"])).fetchone()
            if (forms["total"] and not forms["open"]) or (r["closes_at"] is not None and r["closes_at"] <= now):
                conn.execute("DELETE FROM notify_outbox WHERE id = %s", (r["id"],))
                continue
            link = forms_link(link)
        if r["kind"] in n.GUEST_KINDS:
            link = guest_link(link, r["secret"] if r["kind"] == n.GUEST_INVITE else None)
            subject, text = n.render_guest(r["kind"], r["name"], link, r["secret"])
        else:
            subject, text = n.render(r["kind"], r["name"], link, r["real_run"], cfg.get("announce_place", ""),
                                     lang=r["lang"] or "uk", open_forms=open_forms, deadline=deadline,
                                     two_managers=r["two_managers"])
        payload = {"kind": r["kind"], "template": r["kind"], "recipient_email": r["recipient"], "subject": subject,
                   "text": text, "cycle_name": r["name"], "link": link}
        if cfg.get("teams") and r["kind"] in n.REMINDER_KINDS:  # one call, one row: the host's notifier adds the chat copy
            payload["channels"] = ["mail", "teams"]
        try:
            outcome = send(cfg["webhook_url"], payload, mode=cfg["mode"], allowlist=cfg["allowlist"],
                           shared_secret=cfg["secret"], dev_env=cfg["dev_env"])
        except notifier.blocked_errors:
            counts["blocked"] += not reminder
            continue
        except notifier.send_errors as e:
            status = n.retry_status(r["kind"], r["attempts"] + 1, r["slot"], now)
            conn.execute("UPDATE notify_outbox SET status = %s, attempts = attempts + 1, "
                         "secret = CASE WHEN %s = 'pending' THEN secret END WHERE id = %s", (status, status, r["id"]))
            if not reminder:
                counts["failed" if status == "failed" else "retry"] += 1
                print(f"notify_sender: send failed kind={r['kind']} try={r['attempts'] + 1}: {e}")
            elif not reminder_failed:  # said once a pass: a line per mail would count them
                reminder_failed = True
                print(f"notify_sender: a reminder could not be sent: {e}")
            continue
        if outcome.status == "sent":
            conn.execute("UPDATE notify_outbox SET status = 'sent', attempts = attempts + 1, sent_at = now(), "
                         "secret = NULL WHERE id = %s", (r["id"],))
        elif outcome.status == "dropped_dev":
            conn.execute("UPDATE notify_outbox SET status = 'dropped_dev', secret = NULL WHERE id = %s", (r["id"],))
        if not reminder:
            counts[outcome.status] = counts.get(outcome.status, 0) + 1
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
    """0105: HR's «too few answers» sentence. The database decides when (once a day after 09:00 Kyiv) and what."""
    conn.execute("SELECT refresh_answers_warnings()")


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
                refresh_warnings(conn)
        print("notify_sender: mode off, nothing queued, nothing sent")
        return 0
    with db_guard.connect(os.environ["SURVEYS_NOTIFY_DATABASE_URL"], row_factory=dict_row, autocommit=True) as conn:
        who = conn.execute("SELECT current_user AS u").fetchone()["u"]
        if who != "surveys_notify":
            raise RuntimeError(f"the notify sender must connect as surveys_notify, not {who!r}")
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
