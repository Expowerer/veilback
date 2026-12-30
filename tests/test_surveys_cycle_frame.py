"""The frame of one cycle on the real tables: the stage, the next action and the tabs of each reader, the list of report
states. Needs VEILBACK_TEST_PG_ADMIN_URL."""
import re
import uuid

import report_addresses
from older_cycle import decided
from sealed import sealed
from test_surveys_cycle_manage import client, cycle
from test_surveys_testkeys import ADMIN_URL, conns, db, dbname  # noqa: F401  (fixtures)

ADMIN, HR = ("surveys_admin",), ("surveys_hr",)


def next_code(page: str) -> str:
    return re.search(r'id="next-action" data-code="([a-z_]+)"', page).group(1)


def tabs(page: str) -> list[str]:
    nav = page.split('class="tabs cycle-tabs"', 1)[1].split("</nav>", 1)[0]
    return re.findall(r">([^<>]+)</a>", nav)


def token(c) -> str:
    return re.search(r'name="csrf" value="([^"]+)"', c.get("/app/").text).group(1)


def report(admin, cid, who="a@x.test"):
    admin.execute("INSERT INTO report (cycle_id, reviewee, payload) VALUES (%s, %s, %s)", (cid, who, sealed(admin, cid, who, {})))


@db
def test_a_draft_says_what_is_missing_and_opens_only_the_setup_tabs(conns, dbname):  # noqa: F811
    cid, _ = cycle(conns[0])
    conns[0].execute("UPDATE cycle SET closes_at = now() + interval '30 days' WHERE id = %s", (cid,))
    decided(conns[0], cid)  # the deadline and who reads the reports: nothing stops the launch
    c = client(dbname)
    page = c.get(f"/app/admin/cycles/{cid}").text
    # nothing stops the launch, one list of colleagues waits: the button goes there, the launch stays second
    assert next_code(page) == "open_lists"and f'id="next-button" data-needs-saved href="/app/nominate?cycle={cid}"' in page
    assert f'id="next-launch" data-needs-saved href="/app/admin/cycles/{cid}/launch"' in page and "a@x.test" not in page.split('id="next-action"', 1)[1].split("</section>", 1)[0]
    assert tabs(page) == ["Питання", "Люди", "Налаштування"] and 'aria-current="step"><b>Підготовка' in page
    conns[0].execute("DELETE FROM cycle_question WHERE cycle_id = %s", (cid,))
    page = c.get(f"/app/admin/cycles/{cid}").text
    assert next_code(page) == "questions" and 'id="decisions"' not in page  # the list is on the launch page only
    assert "До запуску відкрито пунктів: 1<" in page and f'id="checklist-link" data-needs-saved href="/app/admin/cycles/{cid}/launch"' in page
    assert f'href="/app/admin/cycles/{cid}?step=f"' in c.get(f"/app/admin/cycles/{cid}/launch").text
    access = c.get(f"/app/admin/cycles/{cid}/access").text  # inside the frame: one heading, not a second one of its own
    assert "Хто бачить звіти</h2>" in access and "Хто бачить звіти:" not in access
    listed = c.get("/app/admin/cycles").text
    assert "Додайте питання" in listed


@db
def test_after_the_collection_each_reader_sees_who_does_the_next_thing(conns, dbname):  # noqa: F811
    cid, _ = cycle(conns[0], "closed", flushed=True)
    admin = client(dbname).get(f"/app/admin/progress/{cid}").text
    assert next_code(admin) == "open_results" and f'href="/app/unlock?cycle={cid}"' in admin
    assert f'href="/app/admin/cycles/{cid}/people"' in admin and tabs(admin)[-2:] == ["Прогрес", "Звіти"]
    hr = client(dbname, scopes=HR).get(f"/app/admin/progress/{cid}").text
    assert next_code(hr) == "open_results" and 'id="next-button"' not in hr and 'id="next-who"' in hr
    assert tabs(hr) == ["Прогрес", "Звіти"]
    there = client(dbname).get(f"/app/unlock?cycle={cid}").text
    assert 'id="stages"' in there and 'id="next-button"' not in there  # no button that leads to the page it is on


@db
def test_the_list_of_report_states(conns, dbname):  # noqa: F811
    owner = conns[0]
    cid, _ = cycle(owner, "closed", flushed=True)
    url = f"/app/admin/cycles/{cid}/reports"
    admin = client(dbname)
    before = admin.get(url).text
    assert "Чекає на відкриття: 1" in before and 'id="to-actions"' not in before
    with owner.transaction():
        owner.execute("SET LOCAL session_replication_role = replica")  # a second person in a cycle already closed
        owner.execute("INSERT INTO participant VALUES (%s, 'b@x.test', 'b@x.test', 'self', true)", (cid,))
    report(owner, cid)
    hr = client(dbname, scopes=HR).get(url).text
    assert "Звіту немає: 1" in hr and f'href="{report_addresses.path(owner, cid, "a@x.test")}"' in hr
    seen = client(dbname).get(url).text  # without the HR right: the reports that exist, no way into them
    assert "Звіту немає" not in seen and "b@x.test" not in seen and "/app/reports/" + str(cid) not in seen
    one = client(dbname, scopes=HR).get(url + "?state=none").text
    assert "b@x.test" in one and "<b>a@x.test</b>" not in one
    assert client(dbname, scopes=("surveys_exec",)).get(url).status_code == 403


@db
def test_the_next_action_the_launch_page_and_the_refusal_say_the_same(conns, dbname):  # noqa: F811
    owner = conns[0]
    cid, _ = cycle(owner)
    owner.execute("UPDATE cycle SET closes_at = now() + interval '30 days', free_text = true WHERE id = %s", (cid,))
    owner.execute("INSERT INTO cycle_question (cycle_id, position, question_id, text, scored, has_comment) "
                  "VALUES (%s, 2, 'q2', 'open', false, true)", (cid,))  # no competency: no form would show it
    decided(owner, cid)
    c = client(dbname)
    base = f"/app/admin/cycles/{cid}"
    assert next_code(c.get(base).text) == "open_question"
    page = c.get(f"{base}/launch").text
    assert 'id="open-question"' in page and "Запустити можна" not in page
    owner.execute("DELETE FROM cycle_question WHERE cycle_id = %s AND question_id = 'q2'", (cid,))
    owner.execute("UPDATE cycle SET access_confirmed_at = NULL, access_confirmed_by = NULL WHERE id = %s", (cid,))
    owner.execute("INSERT INTO cycle_audit (cycle_id, action, actor, detail) "
                  "VALUES (%s, 'participants', 'x@x.test', 'approver of the access choice: changed')", (cid,))
    assert next_code(c.get(base).text) == "access_cleared" and 'id="access-cleared-launch"' in c.get(f"{base}/launch").text


@db
def test_a_refusal_is_a_page_and_another_cycle_is_not_found(conns, dbname):  # noqa: F811
    cid, _ = cycle(conns[0], "closed", flushed=True)
    c = client(dbname)
    html = {"accept": "text/html"}
    stale = c.post(f"/app/admin/cycles/{cid}/archive", data={"csrf": "old"}, headers=html)
    assert stale.status_code == 403 and "Сторінка застаріла" in stale.text
    wrong_way = c.get(f"/app/admin/cycles/{cid}/close", headers=html)  # «back» on the address of a form
    assert wrong_way.status_code == 405 and wrong_way.headers["content-type"].startswith("text/html")
    assert c.get(f"/app/results?cycle={uuid.uuid4()}", headers=html).status_code == 404
    assert c.get(f"/app/admin/progress/{cid}/participation", headers=html).status_code == 404


@db
def test_the_progress_tab_closes_and_opening_all_reports_asks_first(conns, dbname):  # noqa: F811
    owner = conns[0]
    running, _ = cycle(owner, "launched")
    assert f'action="/app/admin/cycles/{running}/close"' in client(dbname).get(f"/app/admin/progress/{running}").text
    cid, _ = cycle(owner, "closed", flushed=True)
    report(owner, cid)
    with owner.transaction():
        owner.execute("SET LOCAL session_replication_role = replica")  # checked already
        owner.execute("UPDATE report SET checked_at = now(), checked_by = 'x@x.test' WHERE cycle_id = %s", (cid,))
    hr = client(dbname, scopes=HR)
    asked = hr.post("/app/results/release", data={"csrf": hr.csrf or token(hr), "cycle": str(cid), "all": "1"})
    assert asked.status_code == 200 and 'id="release-confirm"' in asked.text
    assert owner.execute("SELECT count(*) FROM report WHERE cycle_id = %s AND released_at IS NOT NULL", (cid,)).fetchone()[0] == 0


@db
def test_the_access_page_ends_with_the_approval_and_says_when_the_old_rules_run(conns, dbname):  # noqa: F811
    owner = conns[0]
    cid, _ = cycle(owner)
    c = client(dbname)
    page = c.get(f"/app/admin/cycles/{cid}/access").text
    assert page.index('id="access-recipients"') < page.index('id="access-protected"') < page.index('id="access-hr"')
    old, _ = cycle(owner, "launched")  # launched before the new rules
    page = c.get(f"/app/admin/cycles/{old}/access").text
    assert 'id="old-rules"' in page and 'id="access-recipients"' not in page
    theirs = c.get(f"/app/nominate?cycle={old}").text  # not reviewed here: no «my list»
    assert "Мій список" not in theirs and "Ваш список нижче" not in theirs
    gone = c.get(f"/app/nominate?cycle={uuid.uuid4()}", headers={"accept": "text/html"})
    assert gone.status_code == 404 and "Сторінку не знайдено" in gone.text
