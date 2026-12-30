"""Pages, letters and texts of the last step before 0.1.20: what a reviewer is told about the counting before they answer,
the deadline field, the department map, the 1-2-1 when a manager cannot sign in, the page for adding people and the letters
about lists. Needs VEILBACK_TEST_PG_ADMIN_URL."""
import contextlib
import re
from datetime import datetime, timezone
from types import SimpleNamespace

import psycopg
import pytest
from psycopg.rows import dict_row

from older_cycle import decided, older_rules
from test_pulse_migrations import ADMIN_URL, admin, dbname  # noqa: F401  (fixtures)
from test_surveys_add_people import notifier  # noqa: F401  (the fake notifier)
from test_surveys_archive import app_of, browsers, post
from test_surveys_assistant import env, mail  # noqa: F401 (env is a fixture)
from test_surveys_guards import web_conn
from test_surveys_no_live_participation import approve_empty_list
from test_surveys_report_check import built, bulk, release
from veilback.core import notify as n
from veilback.jobs import notify_sender
from veilback.web import repo_one_to_one

needs_db = pytest.mark.skipif(not ADMIN_URL, reason="VEILBACK_TEST_PG_ADMIN_URL not set (needs a scratch Postgres)")
CFG = {"mode": "live", "webhook_url": "u", "link": "https://x.test/app", "allowlist": frozenset(), "secret": None,
       "dev_env": False}


def launched(env, new_rules):  # noqa: F811
    """ann rates herself and her manager rates her, both forms given out."""
    cid = env.cycle("draft")
    for who, reviewer, role in (("ann", "ann", "self"), ("ann", "mgr", "manager")):
        env.db.execute("INSERT INTO participant (cycle_id, reviewer, reviewee, role, approved) VALUES (%s, %s, %s, %s, true)",
                       (cid, mail(reviewer), mail(who), role))
    if new_rules:
        approve_empty_list(env.db, cid, mail("ann"), mail("mgr"))
        decided(env.db, cid)
    with contextlib.nullcontext() if new_rules else older_rules(env.db):
        env.db.execute("UPDATE cycle SET status = 'launched', launched_at = now(), closes_at = now() + interval '10 days' "
                       "WHERE id = %s", (cid,))
    return cid


def notify_conn(env):  # noqa: F811
    conn = psycopg.connect(env.dsn, autocommit=True, row_factory=dict_row)
    conn.execute("SET ROLE surveys_notify")
    return conn


def own_form(client):
    listed = client.get("/app/reviews").text
    return client.get(re.search(r'href="(/app/reviews/a/[^"#]+)', listed).group(1)).text


@needs_db
@pytest.mark.parametrize("new_rules", [True, False])
def test_the_form_tells_how_scores_are_counted_before_the_answer(env, new_rules):  # noqa: F811
    cid = launched(env, new_rules)
    page = own_form(browsers(app_of(env), "mgr")["mgr"])
    if not new_rules:
        assert 'id="score-rules"' not in page
        return
    block = page.split('<details class="small" id="score-rules">')[1].split("</details>")[0]  # folded
    rules = env.db.execute("SELECT score_rules FROM cycle WHERE id = %s", (cid,)).fetchone()["score_rules"]
    for group in ("manager", "peer", "report"):
        assert str(rules[group]) in block
    assert f"{float(rules['medium']):.2f}" in block and f"{float(rules['high']):.2f}" in block
    assert "«Система»" not in block and page.index('id="score-rules"') < page.index('id="af-form"')


@needs_db
@pytest.mark.parametrize("new_rules", [True, False])
def test_the_launch_letter_says_where_the_counting_is_told(env, notifier, new_rules):  # noqa: F811
    launched(env, new_rules)
    letters = []

    def send(url, payload, **kw):
        letters.append(payload)
        return SimpleNamespace(status="sent")

    with notify_conn(env) as conn:
        now = datetime.now(timezone.utc)
        notify_sender.queue_events(conn, now)
        notify_sender.send_pending(conn, now, CFG, send)
    [text] = [p["text"] for p in letters if p["kind"] == n.LAUNCHED and p["recipient_email"] == mail("mgr")]
    assert ("Як рахуються оцінки" in text) is new_rules
    assert ("#my-forms" in text) is new_rules


@needs_db
def test_the_deadline_field_does_not_say_optional(env):  # noqa: F811
    cid = env.cycle("draft")
    page = browsers(app_of(env), "adm")["adm"].get(f"/app/admin/cycles/{cid}?step=s").text
    field = page.split('for="closes_at"')[1].split("</div>")[0]
    assert "Дедлайн (за Києвом)</label>" in field and "необовʼязково" not in field
    assert "Без дедлайну цикл не запускається" in field


@needs_db
@pytest.mark.parametrize("new_rules", [True, False])
def test_the_add_people_page_says_who_gets_a_late_report(env, new_rules):  # noqa: F811
    cid = launched(env, new_rules)
    page = browsers(app_of(env), "adm")["adm"].get(f"/app/admin/cycles/{cid}/add-people").text
    assert ('id="late-report"' in page) is new_rules


# ---- S12: the letters about lists and about more reports
def test_the_letters_about_lists_and_more_reports_say_what_is_true():
    for lang, waits, approve, old in (
            ("uk", "форм про цю людину ніхто не отримає", "жодна форма", "не отримають форм"),
            ("en", "nobody gets a form about", "no form about", "get no form")):
        for kind, none_sent in ((n.LISTS_WAIT, waits), (n.APPROVE_LIST, approve)):
            held = n.render(kind, "c", "L", lang=lang, together=True)[1]
            assert none_sent in held and old not in held
            assert old in n.render(kind, "c", "L", lang=lang)[1]
    more = n.render(n.ONE_TO_ONE, "c", "L", later=True, owner_rules=True)[1]
    assert "перевірив" not in more and "відкрито" in more


@needs_db
def test_the_sender_uses_the_text_of_forms_that_go_together(env, notifier):  # noqa: F811
    cid = launched(env, True)
    env.db.execute("INSERT INTO notify_outbox (kind, cycle_id, recipient, slot) VALUES (%s, %s, %s, 'once')",
                   (n.LISTS_WAIT, cid, mail("mgr")))
    env.db.execute("INSERT INTO peer_list (cycle_id, reviewee, held) VALUES (%s, %s, true) "
                   "ON CONFLICT (cycle_id, reviewee) DO UPDATE SET held = true", (cid, mail("ann")))
    with env.db.transaction():  # settings are locked after the launch
        env.db.execute("SET LOCAL session_replication_role = replica")
        env.db.execute("UPDATE cycle SET peers_open = true, reviewer_mode = 'manager' WHERE id = %s", (cid,))
    letters = []

    def send(url, payload, **kw):
        letters.append(payload)
        return SimpleNamespace(status="sent")

    with notify_conn(env) as conn:
        notify_sender.send_pending(conn, datetime.now(timezone.utc), CFG, send)
    [text] = [p["text"] for p in letters if p["kind"] == n.LISTS_WAIT]
    assert "форм про цю людину ніхто не отримає" in text


@needs_db
def test_a_manager_who_cannot_sign_in_holds_no_one_to_one(env, notifier):  # noqa: F811
    cid = built(env, new_rules=True)
    hr = browsers(app_of(env), "hr")["hr"]
    bulk(hr, cid, mail("ann"))
    release(hr, cid, mail("ann"))
    with env.db.transaction():  # the direct manager was added by hand and has not joined
        env.db.execute("SET LOCAL session_replication_role = replica")
        env.db.execute("INSERT INTO directory (work_email, display_name, person_key) VALUES ('new@x.test', 'New', 'hand:new')")
        env.db.execute("INSERT INTO manual_person (person_key, work_email, display_name, added_by) "
                       "VALUES ('hand:new', 'new@x.test', 'New', 'adm@x.test')")
        env.db.execute("UPDATE report SET access_manager_person = 'hand:new', access_manager2_person = 'k-boss' "
                       "WHERE cycle_id = %s AND reviewee = %s", (cid, mail("ann")))

    def who():
        with env.web() as conn:
            tasks = [w for w in (mail("boss"), "new@x.test")
                     if mail("ann") in [r["reviewee"] for r in repo_one_to_one.for_manager(conn, w)]]
        env.db.execute("DELETE FROM notify_outbox")
        env.db.execute("DELETE FROM one_to_one_notice")
        with notify_conn(env) as conn:
            notify_sender.queue_events(conn, datetime.now(timezone.utc))
        return tasks, [r["recipient"] for r in env.db.execute(
            "SELECT recipient FROM notify_outbox WHERE kind = %s ORDER BY 1", (n.ONE_TO_ONE,)).fetchall()]

    assert who() == ([mail("boss")], [mail("boss")])
    assert "Нікому провести 1-2-1" not in hr.get(f"/app/results?tab=rel&cycle={cid}").text
    with env.db.transaction():  # no second manager either
        env.db.execute("SET LOCAL session_replication_role = replica")
        env.db.execute("UPDATE report SET access_manager2_person = NULL WHERE cycle_id = %s AND reviewee = %s",
                       (cid, mail("ann")))
    assert who() == ([], [])
    assert "Нікому провести 1-2-1" in hr.get(f"/app/results?tab=rel&cycle={cid}").text
    person = browsers(app_of(env), "ann")["ann"].get(f"/app/reports/{cid}/{mail('ann')}")
    assert person.status_code == 200 and "Керівник проводить з вами зустріч" not in person.text


def test_only_the_first_launch_letter_of_a_new_cycle_has_the_sentence():
    for lang, words in (("uk", "Як рахуються оцінки"), ("en", "How the scores are counted")):
        assert words in n.render(n.LAUNCHED, "c", "L", lang=lang, owner_rules=True)[1]
        for other in (dict(), dict(owner_rules=True, later=True)):
            assert words not in n.render(n.LAUNCHED, "c", "L", lang=lang, **other)[1]


@needs_db
@pytest.mark.parametrize("new_rules", [True, False])
def test_the_results_tab_names_the_older_report_settings_for_an_older_cycle_only(env, new_rules):  # noqa: F811
    cid = built(env, new_rules=new_rules)
    page = browsers(app_of(env), "hr")["hr"].get(f"/app/results?tab=rel&cycle={cid}").text
    assert "Рівень доступу до звітів" in page and ("Налаштування циклу: керівник бачить" in page) is not new_rules


@needs_db
@pytest.mark.parametrize("new_rules", [True, False])
def test_the_progress_page_says_the_forty_percent_letter_is_judged_for_the_whole_cycle(env, new_rules):  # noqa: F811
    cid = launched(env, new_rules)
    client = browsers(app_of(env), "adm")["adm"]
    page = client.get(f"/app/admin/progress/{cid}").text
    assert ('id="low-letter-rule"' in page) is new_rules
    if new_rules:
        assert "для всього циклу разом" in page and "кожен керівник" in page
        client.cookies.set("sv-lang", "en", path="/app")
        assert "for the whole cycle together" in client.get(f"/app/admin/progress/{cid}").text


@needs_db
@pytest.mark.parametrize("new_rules", [True, False])
def test_the_add_people_page_says_that_a_late_manager_gets_no_report(env, new_rules):  # noqa: F811
    cid = launched(env, new_rules)
    env.db.execute("DELETE FROM participant WHERE cycle_id = %s AND role = 'manager'", (cid,))
    admin_client = browsers(app_of(env), "adm")["adm"]
    page = post(admin_client, f"/app/admin/cycles/{cid}/add-people", kind="one", reviewee=mail("ann"), reviewer=mail("mgr"),
                role="manager").text
    assert 'id="one-manager"' in page and ('id="late-manager"' in page) is new_rules
