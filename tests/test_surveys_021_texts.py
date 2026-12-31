"""Texts corrected in 0.1.21: no code of a line break on a page, the launch that is running, one warning about a short list,
the 1-2-1 nobody holds, who gets the report, people whose list nobody approved. Most of it needs
VEILBACK_TEST_PG_ADMIN_URL."""
import ast
import json
import pathlib
import re

import pytest

from sealed import sealed
from test_pulse_migrations import ADMIN_URL, admin, dbname  # noqa: F401  (fixtures)
from test_surveys_archive import app_of, browsers, post
from test_surveys_assistant import env, mail  # noqa: F401 (env is a fixture)
from test_surveys_peer_lists import World
from test_surveys_people import app_on, signed
from test_surveys_report_check import built, bulk, release
from test_surveys_team_report import by, cycle as team_cycle, team  # noqa: F401 (team is a fixture)
from veilback import i18n
from veilback.core import cycle_stage
from veilback.web import launch_jobs
from veilback.web.screens import answer_form, shell

needs_db = pytest.mark.skipif(not ADMIN_URL, reason="VEILBACK_TEST_PG_ADMIN_URL not set (needs a scratch Postgres)")
WEB = pathlib.Path(shell.__file__).resolve().parents[1]


@pytest.fixture
def w(admin):  # noqa: F811
    w = World(admin)
    w.hrp = f"hrp-{w.tag}@x.test"  # the HR right only
    admin.execute("INSERT INTO directory (work_email, display_name, person_key) VALUES (%s, %s, %s)",
                  (w.hrp, f"HRP {w.tag}", f"k-hrp-{w.tag}"))
    admin.execute("INSERT INTO directory_grant (email, scope, person_key) VALUES (%s, 'surveys_hr', %s)",
                  (w.hrp, f"k-hrp-{w.tag}"))
    admin.execute("INSERT INTO sync_status SELECT x, now() FROM unnest(ARRAY['directory', 'grants']) x ON CONFLICT DO NOTHING")
    return w


def test_no_template_or_label_shows_the_code_of_a_line_break():
    code = re.compile(r"\\[nrt]")
    found = []
    for path in sorted((WEB / "templates").rglob("*.html")):
        source = path.read_text(encoding="utf-8")
        text = re.sub(r"<script\b.*?</script>", "", re.sub(i18n.JINJA, "", source, flags=re.S), flags=re.S)
        found += [(path.name, m.group()) for m in code.finditer(text)]
        found += [(path.name, piece) for piece in i18n.pieces(source) if code.search(piece)]
    for path in sorted((WEB / "locale").rglob("*.json")):
        found += [(path.name, t) for pair in json.loads(path.read_text(encoding="utf-8")).items() for t in pair if code.search(t)]
    for path in sorted(WEB.parent.rglob("*.py")):
        found += [(path.name, n.value) for n in ast.walk(ast.parse(path.read_text(encoding="utf-8")))
                  if isinstance(n, ast.Constant) and isinstance(n.value, str) and i18n.CYRILLIC.search(n.value) and code.search(n.value)]
    assert found == []


def test_the_trial_does_not_say_that_hr_reads_the_report_first():
    source = (WEB / "templates" / "trial.html").read_text(encoding="utf-8")
    [text] = [p for p in i18n.pieces(source) if p.startswith("У справжньому циклі HR")]
    assert "читає звіт" not in text and "технічний крок" in text
    assert "лише загальну оцінку, оцінки компетенцій і рівень" in text
    english = i18n.template_catalog("trial.html")[text]
    assert "reads" not in english and "technical step" in english and "only the total score" in english


# ---- the launch that is running
def test_a_running_launch_is_the_next_action_whatever_is_open():
    f = cycle_stage.Facts("draft", launching=True, missing=("deadline",), waiting=2, admin=True)
    assert cycle_stage.next_action(f) == ("launching", False, None)
    assert cycle_stage.next_action(f._replace(status="launched", deadline="ahead")).code == "wait"


@needs_db
def test_the_frame_says_that_the_launch_is_running(w, dbname, monkeypatch):  # noqa: F811
    cid = w.cycle()
    w.peers(cid, w.a, ["p1"])
    c = signed(app_on(dbname), w.hr)
    assert 'data-code="launching"' not in c.get(f"/app/admin/cycles/{cid}/launch").text
    monkeypatch.setattr(launch_jobs, "is_running", lambda key: str(key) == str(cid))
    for url in (f"/app/admin/cycles/{cid}/launch", f"/app/admin/cycles/{cid}"):
        page = c.get(url).text
        action = page.split('id="next-action"', 1)[1].split("</section>", 1)[0]
        assert 'data-code="launching"' in action and "Запуск триває" in action and "Запускати можна" not in page
        assert 'id="next-button"' not in action and 'id="next-launch"' not in action
    c.cookies.set("sv-lang", "en", path="/app")
    assert "The launch is in progress" in c.get(f"/app/admin/cycles/{cid}").text.split('id="next-title"')[1][:60]


# ---- one warning about a short list
@needs_db
def test_a_list_of_two_colleagues_is_warned_about_once(w, dbname):  # noqa: F811
    app = app_on(dbname)
    cid = w.cycle()
    w.peers(cid, w.a, ["p1", "p2"])
    page = signed(app, w.a).get(f"/app/nominate?cycle={cid}").text
    assert page.count("data-thin") == 1 and page.count("У списку менше") == 1
    w.conn.execute("UPDATE participant SET approved = true WHERE cycle_id = %s AND role = 'peer'", (cid,))
    page = signed(app, w.a).get(f"/app/nominate?cycle={cid}").text  # approved: the short line stays
    assert "data-thin" not in page and page.count("У списку менше") == 1


@needs_db
def test_the_administrator_who_picks_is_warned_once_too(w, dbname):  # noqa: F811
    cid = w.cycle(mode="admin", people=("a",))
    w.peers(cid, w.a, ["p1", "p2"])
    page = signed(app_on(dbname), w.hr).get(f"/app/nominate?cycle={cid}").text
    assert page.count("data-thin") == 1 and "менше 3 колег</span>" not in page


# ---- the 1-2-1 nobody holds
@needs_db
def test_a_manager_who_is_no_recipient_is_not_called_missing(env):  # noqa: F811
    cid = built(env, new_rules=True)
    hr = browsers(app_of(env), "hr")["hr"]
    bulk(hr, cid, mail("ann"))
    release(hr, cid, mail("ann"))
    with env.db.transaction():
        env.db.execute("SET LOCAL session_replication_role = replica")
        env.db.execute("UPDATE report SET access_manager_person = NULL, access_manager2_person = NULL "
                       "WHERE cycle_id = %s AND reviewee = %s", (cid, mail("ann")))
    page = hr.get(f"/app/results?tab=rel&cycle={cid}").text
    cell = page.split("<td>Ann")[1].split('<td class="meet">')[1].split("</td>")[0]
    assert "Нікому провести 1-2-1" in cell and "Ніхто з отримувачів звіту не проводить цю зустріч" in cell
    assert "керівник" not in cell.lower()


# ---- who gets the report, on the form
@pytest.mark.parametrize("lang, alone, together", [
    ("uk", "Звіт отримає лише людина, про яку ця форма; HR оцінок не бачить.",
     "Звіт отримають: людина, про яку ця форма, прямий керівник, ще названі люди: 2; HR оцінок не бачить."),
    ("en", "Only the person this form is about gets the report; HR do not see the scores.",
     "The report goes to: the person this form is about, the direct manager, more named people: 2; HR do not see the scores.")])
def test_the_line_about_the_readers_is_one_plain_sentence(lang, alone, together):
    token = i18n.use(lang)
    try:
        nobody = {"manager": False, "manager2": False, "named": 0, "hr": False}
        assert answer_form.r4_readers(nobody)["readers"] == alone
        assert ("HR" in answer_form.r4_readers(nobody)["opens"]) and ("обмежений" if lang == "uk" else "limited time") in answer_form.r4_readers()["opens"]
        assert answer_form.r4_readers({**nobody, "manager": True, "named": 2})["readers"] == together
    finally:
        i18n.reset(token)


# ---- no report because nobody approved the list
def opened(w, cid, who):
    """The collection is over and the results are open: a report about `who` only."""
    w.finish(cid)
    with w.conn.transaction():
        w.conn.execute("SET LOCAL session_replication_role = replica")
        w.conn.execute("INSERT INTO report (cycle_id, reviewee, payload) VALUES (%s, %s, %s)", (cid, who, sealed(w.conn, cid, who, {})))


@needs_db
def test_the_reports_tab_names_who_has_no_report_for_want_of_an_approved_list(w, dbname):  # noqa: F811
    cid = w.cycle(people=("a", "b", "p4"))
    w.peers(cid, w.a, ["p1", "p2"])
    for who in (w.b, w.p4):  # both lists approved: b has a report, about p4 nobody answered
        w.peers(cid, who, ["p1", "p2", "p3"], approved=True)
    w.launch(cid)
    names = {k: w.conn.execute("SELECT display_name FROM directory WHERE work_email = %s", (getattr(w, k),)).fetchone()[0]
             for k in ("a", "b", "p4")}
    app, url = app_on(dbname), f"/app/admin/cycles/{cid}/reports"
    assert 'id="never-approved"' not in signed(app, w.hr).get(url).text  # not before the opening
    opened(w, cid, w.b)
    def line(reader):
        page = signed(app, reader).get(url)
        assert page.status_code == 200
        return page.text.split('id="never-approved">')[1].split("</p>")[0]

    for reader in (w.hr, w.hrp):  # an administrator and HR who are not on the HR list of the cycle: no name
        assert line(reader) == "Якщо список колег ніхто не погодив, звіту про людину немає. Імена бачить лише HR зі списку циклу."
    with w.conn.transaction():
        w.conn.execute("SET LOCAL session_replication_role = replica")
        w.conn.execute("INSERT INTO cycle_hr_viewer (cycle_id, person_key) SELECT %s, person_key FROM directory WHERE work_email = %s",
                       (cid, w.hrp))
    assert line(w.hrp) == f"Ці люди не мають звіту, бо їхній список колег ніхто не погодив: {names['a']}."  # not a word about p4
    c = signed(app, w.hrp)
    c.cookies.set("sv-lang", "en", path="/app")
    assert "These people have no report because nobody approved their list of colleagues: " + names["a"] in c.get(url).text
    assert signed(app, w.a).get(url).status_code == 403


@needs_db
def test_a_person_with_other_forms_given_out_is_not_on_that_line(w, dbname):  # noqa: F811
    cid = w.cycle()
    w.conn.execute("UPDATE cycle SET forms_together = false WHERE id = %s", (cid,))
    w.peers(cid, w.a, ["p1", "p2"])
    w.peers(cid, w.b, ["p1", "p2", "p3"], approved=True)
    w.launch(cid)
    opened(w, cid, w.b)
    page = signed(app_on(dbname), w.hr).get(f"/app/admin/cycles/{cid}/reports")
    assert page.status_code == 200 and 'id="never-approved"' not in page.text  # it would say that nobody answered


# ---- the check of reports: what each reader of HR is told
def hr_too(env, who):  # noqa: F811
    """The HR right without a place on the HR list of the cycle."""
    env.db.execute("INSERT INTO directory_grant (email, scope, person_key) VALUES (%s, 'surveys_hr', %s)", (mail(who), "k-" + who))


def on_the_list(env, cid, who):  # noqa: F811
    with env.db.transaction():
        env.db.execute("SET LOCAL session_replication_role = replica")
        env.db.execute("INSERT INTO cycle_hr_viewer (cycle_id, person_key) VALUES (%s, %s)", (cid, "k-" + who))


def english(client):
    client.cookies.set("sv-lang", "en", path="/app")
    return client


def test_checked_reports_that_wait_are_the_next_action_before_nothing_to_do():
    f = cycle_stage.Facts("closed", has_reports=True, report_check=True, unchecked=1, own_unchecked=1, unopened=3, hr=True)
    assert cycle_stage.next_action(f) == ("publish", True, "hr")
    assert cycle_stage.next_action(f._replace(unopened=1)).code == "check_other"
    assert cycle_stage.next_action(f._replace(unchecked=2)).code == "check"  # somebody else's report waits for a check too


@needs_db
def test_the_readers_own_report_is_checked_by_any_other_person_of_hr(env):  # noqa: F811
    cid = built(env, new_rules=True)
    hr_too(env, "ann")
    ann, url = browsers(app_of(env), "ann")["ann"], f"/app/results?tab=rel&cycle={cid}"
    assert post(ann, "/app/results/check", cycle=str(cid), all="1").status_code == 303
    action = ann.get(f"/app/admin/cycles/{cid}/reports").text.split('id="next-action"', 1)[1].split("</section>", 1)[0]
    assert 'data-code="publish"' in action and "робити нічого" not in action
    assert release(ann, cid).status_code == 303
    page = ann.get(url).text
    assert 'data-code="check_other"' in page and "Його перевіряє інша людина з HR. Вам тут робити нічого." in page
    assert "Another person from HR checks it." in english(ann).get(url).text


@needs_db
def test_the_only_person_of_hr_outside_the_list_is_told_what_to_ask_for(env):  # noqa: F811
    cid = built(env, new_rules=True)
    env.db.execute("DELETE FROM directory_grant WHERE scope = 'surveys_hr'")
    hr_too(env, "ann")
    ann, url = browsers(app_of(env), "ann")["ann"], f"/app/results?tab=rel&cycle={cid}"
    hint = "Зараз право HR маєте лише ви, а звіт про себе перевіряє інша людина."
    page = ann.get(url).text
    assert 'id="report-unsaid"' in page and hint in page
    env.db.execute("DELETE FROM report WHERE cycle_id = %s AND reviewee = %s", (cid, mail("ann")))
    assert hint in ann.get(url).text  # it does not tell whether there is a report about the reader
    hr_too(env, "eve")
    assert hint not in ann.get(url).text
    env.db.execute("DELETE FROM directory_grant WHERE scope = 'surveys_hr' AND person_key = 'k-ann'")
    page = browsers(app_of(env), "eve")["eve"].get(url).text  # alone too, but nobody reviews this person
    assert 'id="report-unsaid"' in page and "ask-for-hr" not in page


@needs_db
def test_hr_outside_the_list_reads_before_the_button_that_the_mark_stays(env):  # noqa: F811
    cid = built(env, new_rules=True)
    hr_too(env, "boss")
    boss, url = browsers(app_of(env), "boss")["boss"], f"/app/results?tab=rel&cycle={cid}"
    text = "Зняти позначку ви потім не зможете: це може лише HR зі списку циклу, і лише до відкриття звіту."
    page = boss.get(url).text
    assert text in page and page.index(text) < page.index("Позначити всі перевіреними")
    assert "You will not be able to take the mark back" in english(boss).get(url).text


@needs_db
def test_after_the_steps_for_all_the_page_says_one_true_thing(env):  # noqa: F811
    hr_too(env, "boss")
    app = app_of(env)

    def note(boss, answer):
        assert answer.status_code == 303
        page = boss.get(answer.headers["location"]).text
        assert "Збережено." not in page
        return re.search(r'<div class="note ok"[^>]*>([^<]+)<', page).group(1)

    for checked in ((), ("ann",), ("ann", "bob", "cat", "dan")):  # nothing, one and every report opened: one text
        cid = built(env, new_rules=True)
        people = browsers(app, "hr", "boss")
        if checked:
            bulk(people["hr"], cid, *map(mail, checked))
        assert note(people["boss"], release(people["boss"], cid)) == \
            "Перевірені звіти відкрито. Неперевірені лишаються закритими.", checked
    cid = built(env, new_rules=True)
    boss = browsers(app, "boss")["boss"]
    for _ in range(2):  # the second time there is nothing left to mark
        marked = note(boss, post(boss, "/app/results/check", cycle=str(cid), all="1"))
        assert marked == "Звіти, які чекали перевірки, позначено. Звіту про себе ви позначити не можете."


@needs_db
def test_hr_outside_the_list_is_asked_before_opening_also_when_nothing_is_checked(env):  # noqa: F811
    """A question shown only when a checked report waits would tell this reader the state the page keeps quiet about."""
    hr_too(env, "boss")
    app, pages = app_of(env), []
    for checked in ((), ("ann",)):
        cid = built(env, new_rules=True)
        people = browsers(app, "hr", "boss")
        if checked:
            bulk(people["hr"], cid, *map(mail, checked))
        answer = post(people["boss"], "/app/results/release", cycle=str(cid), all="1")
        assert answer.status_code == 200 and "Так, відкрити" in answer.text, checked
        pages.append(re.sub(r'value="[^"]*"', "", answer.text).replace(str(cid), ""))
    assert pages[0] == pages[1]


@needs_db
def test_a_cycle_without_the_check_step_is_not_told_about_checked_reports(env):  # noqa: F811
    hr_too(env, "boss")
    cid = env.cycle("closed", new_rules=True)
    env.db.execute("INSERT INTO published_counts (cycle_id, destroyed) VALUES (%s, 8)", (cid,))
    boss = browsers(app_of(env), "boss")["boss"]
    page = boss.get(f"/app/results?tab=rel&cycle={cid}").text.split('id="report-unsaid"')[1]
    assert "Ви можете відкрити лише всі звіти разом." in page and "означити" not in page and "перевіря" not in page
    asked = post(boss, "/app/results/release", cycle=str(cid), all="1").text
    assert "Буде відкрито всі звіти цього циклу." in asked and "перевірені" not in asked
    done = boss.get(release(boss, cid).headers["location"]).text
    assert "Звіти цього циклу відкрито." in done and "еперевірені" not in done


# ---- the number of reports not opened yet
@needs_db
def test_only_the_hr_list_reads_how_many_reports_are_not_opened(team):  # noqa: F811
    cid = team_cycle(team, "zzWAIT", by("mgr", (4, 4, 4), (4, 4, 4), (4, 4, 4), (4, 4, 4)), checked=("p1",), new_rules=True)
    team.db.execute("UPDATE report SET released_at = now() WHERE cycle_id = %s AND checked_at IS NOT NULL", (cid,))
    report = f"/app/reports/{cid}/{mail('p1')}"
    people = browsers(app_of(team), "hr", "exec", "p1", "mgr")

    def line(who, url, mark):
        page = people[who].get(url)
        assert page.status_code == 200, who
        return re.sub("<[^>]+>", "", page.text.split(f'id="{mark}">')[1].split("</p>")[0]).strip()

    for who in ("hr", "exec"):  # HR outside the list and the top management
        assert line(who, "/app/heatmap", "not-opened") == \
            "Цикл «zzWAIT»: ще не всі звіти відкрито. Аналітика цього циклу зʼявиться, коли відкрито всі."
    assert "median-waits" not in people["p1"].get(report).text  # SCR-3: no median on one's own report
    assert line("mgr", report, "median-waits") == "Типова оцінка у відділі зʼявиться, коли відкрито всі звіти циклу."
    on_the_list(team, cid, "hr")
    assert "ще не відкрито звітів: 3." in line("hr", "/app/heatmap", "not-opened")
    english(people["exec"])
    assert "not all reports are opened yet. The analytics" in line("exec", "/app/heatmap", "not-opened")
    hr_too(team, "mgr")  # a person of the list reads the number under the median of the report too
    on_the_list(team, cid, "mgr")
    assert line("mgr", report, "median-waits").endswith("Ще не відкрито: 3.")


# ---- the administrator whose own list needs somebody else
def own_row(w, cid, reviewer, role):
    w.conn.execute("INSERT INTO participant (cycle_id, reviewee, reviewer, role, approved) VALUES (%s, %s, %s, %s, true)",
                   (cid, w.hr, reviewer, role))


@needs_db
@pytest.mark.parametrize("mode, text, english_text", [
    ("employee", "Керівника в довіднику не знайдено: ваш список погоджує інший адміністратор циклу або HR.",
     "your list is approved by another administrator of the cycle or by HR."),
    ("manager", "Керівника в довіднику не знайдено: колег у ваш список додає інший адміністратор циклу.",
     "another administrator of the cycle adds the peers to your list."),
    ("approver", "Ваш власний список погоджує інший адміністратор циклу або HR.",
     "Your own list is approved by another administrator of the cycle or by HR.")])
def test_an_administrator_reads_who_approves_their_own_list(w, dbname, mode, text, english_text):  # noqa: F811
    cid = w.cycle(mode=mode, approver=w.hr if mode == "approver" else None)
    own_row(w, cid, w.hr, "self")
    c, url = signed(app_on(dbname), w.hr), f"/app/nominate?cycle={cid}"
    if mode != "approver":  # nobody stands above: the administrator does it here
        assert text not in c.get(url).text
        own_row(w, cid, w.m, "manager2")
    w.peers(cid, w.hr, ["p1", "p2", "p3"])
    page = c.get(url).text
    assert text in page and "затверджує адміністратор." not in page and "колег додає адміністратор." not in page
    assert "data-approve-list" not in page
    assert english_text in english(c).get(url).text


@needs_db
def test_the_waiting_own_list_of_an_administrator_who_assigns_the_peers(w, dbname):  # noqa: F811
    w.conn.execute("UPDATE directory SET manager_email = %s WHERE work_email = %s", (w.m, w.hr))
    cid = w.cycle(mode="admin", people=("a",))
    own_row(w, cid, w.hr, "self")
    c, url = signed(app_on(dbname), w.hr), f"/app/nominate?cycle={cid}"
    text = "Ваш власний список погоджує інший адміністратор циклу або HR."
    assert text not in c.get(url).text
    w.launch(cid)
    page = c.get(url).text
    assert text in page and "data-list-waits" in page
