"""Small page fixes of 0.1.21: the page of colleagues after the launch does not contradict itself, the menu shows «Моя
команда» only to somebody the page has something for, a pulse wave answered while acting says so. Needs
VEILBACK_TEST_PG_ADMIN_URL (skipped without it)."""
import re

import pytest

import test_pulse_web as pulse_web
from test_pulse_migrations import ADMIN_URL, admin, dbname  # noqa: F401  (fixtures)
from test_pulse_web import ADM, make_client, seeded  # noqa: F401  (seeded: a fixture)
from test_surveys_peer_lists import w, web  # noqa: F401  (fixtures)
from test_surveys_people import app_on, signed
from veilback.web import repo_act_as, repo_team

pytestmark = pytest.mark.skipif(not ADMIN_URL, reason="VEILBACK_TEST_PG_ADMIN_URL not set (needs a scratch Postgres)")
CHOOSE, MANAGER = "Оберіть колег, які вас оцінять", "Керівника в довіднику не знайдено"
CHANGE = "ще можна змінити й погодити до дедлайну"
APPROVE = "ще можна погодити до дедлайну"
CANNOT = "пропонувати й затверджувати їх тут не можна"


def right(w, who, scope):
    w.conn.execute("INSERT INTO directory_grant (email, scope, person_key) SELECT work_email, %s, person_key FROM directory "
                   "WHERE work_email = %s", (scope, who))


def owned(w, cid):
    """The administrator of the world administers this cycle."""
    w.conn.execute("INSERT INTO cycle_admin (cycle_id, person_key, owner, added_by) VALUES (%s, %s, true, '')", (cid, f"k-hr-{w.tag}"))
    return cid


# ---- the page of colleagues
def test_somebody_who_is_not_reviewed_is_not_asked_to_choose(w, dbname):  # noqa: F811
    cid = owned(w, w.cycle())
    w.peers(cid, w.a, ["p1", "p2", "p3"])
    app = app_on(dbname)
    pages = {who: signed(app, getattr(w, who)).get(f"/app/nominate?cycle={cid}").text for who in ("hr", "m", "a")}
    for who in ("hr", "m"):  # the administrator and the manager: only the lists they work on
        assert CHOOSE not in pages[who] and MANAGER not in pages[who] and "Ваш керівник" not in pages[who], who
        assert f"A {w.tag}" in pages[who] and "Вас немає серед учасників" not in pages[who], who
    assert CHOOSE in pages["a"] and "Ваш керівник" in pages["a"] and "Мій список" in pages["a"]
    w.launch(cid)
    page = signed(app, w.hr).get(f"/app/nominate?cycle={cid}").text
    assert CHOOSE not in page and MANAGER not in page and CHANGE in page


def test_after_the_launch_the_page_promises_only_what_this_reader_can_do(w, dbname):  # noqa: F811
    right(w, w.z, "surveys_hr")  # HR, not an administrator
    cid = w.cycle(mode="admin")
    w.peers(cid, w.a, ["p1", "p2", "p3"])  # not approved: the list waits
    w.launch(cid)
    app = app_on(dbname)
    hr = signed(app, w.z).get(f"/app/nominate?cycle={cid}").text
    assert APPROVE in hr and "data-approve-list" in hr and "Ви лише погоджуєте списки" in hr
    assert CHANGE not in hr and CANNOT not in hr
    person = signed(app, w.b).get(f"/app/nominate?cycle={cid}").text  # reviewed there, nothing to do
    assert CANNOT in person and CHANGE not in person and APPROVE not in person

    other = w.cycle()
    w.peers(other, w.a, ["p1", "p2", "p3"])
    w.peers(other, w.b, ["p1", "p2", "p3"], approved=True)
    w.launch(other)
    texts = {who: signed(app, getattr(w, who)).get(f"/app/nominate?cycle={other}").text for who in ("m", "a", "b", "z")}
    assert CHANGE in texts["m"] and CHANGE in texts["a"] and APPROVE in texts["z"] and CHANGE not in texts["z"]
    # their own list is decided: nothing to choose and nothing promised
    assert CHANGE not in texts["b"] and APPROVE not in texts["b"] and CHOOSE not in texts["b"]
    assert "Колеги, які вас оцінять" in texts["b"] and CHOOSE in texts["a"]


def test_the_approver_and_an_empty_page_say_one_thing(w, dbname):  # noqa: F811
    cid = w.cycle(mode="approver", approver=w.z, people=("a",))
    app = app_on(dbname)
    page = signed(app, w.z).get(f"/app/nominate?cycle={cid}").text
    assert "Ви затверджуєте списки колег у цьому циклі." in page and CHOOSE not in page and "Ваш власний список" not in page
    alone = owned(w, w.cycle(people=()))
    page = signed(app, w.hr).get(f"/app/nominate?cycle={alone}").text
    assert page.count("Вас немає серед учасників цього циклу") == 1 and CHOOSE not in page


# ---- «Моя команда» in the menu
def offered(app, who) -> bool:
    return 'href="/app/team"' in signed(app, who).get("/app/").text


def test_the_menu_shows_the_team_only_when_the_page_has_something(w, web, dbname):  # noqa: F811
    app = app_on(dbname)
    assert offered(app, w.m) and not offered(app, w.z) and not offered(app, w.p1)
    # a manager chosen by hand in a draft that is still prepared: the page shows them nothing, the menu gives no hint
    draft = w.cycle(people=())
    w.conn.execute("INSERT INTO participant (cycle_id, reviewee, reviewer, role, approved) VALUES (%s, %s, %s, 'manager', true)",
                   (draft, w.p1, w.p2))
    assert not repo_team.has_anyone(web, w.p2) and not offered(app, w.p2)
    # the named approver: from the moment the choice of colleagues is open
    cid = w.cycle(mode="approver", approver=w.z, peers_open=False)
    assert not repo_team.has_anyone(web, w.z)
    w.conn.execute("UPDATE cycle SET peers_open = true WHERE id = %s", (cid,))
    assert repo_team.has_anyone(web, w.z) and "немає людей, для яких ви є керівником" in signed(app, w.z).get("/app/team").text


# ---- the mark of a pulse wave answered while acting
def test_the_page_of_a_wave_says_that_answers_were_given_while_acting(dbname, seeded, admin):  # noqa: F811
    client, _ = make_client(dbname)
    _, made = pulse_web.draft(client, name="TEST acted")
    cid = pulse_web.wave_id(made)
    url = f"/app/pulse/waves/{cid}"
    assert client.post(f"{url}/launch", data=pulse_web.HOLDERS, headers=ADM).status_code == 303
    assert 'id="acted-note"' not in client.get(url, headers=ADM).text
    admin.execute("INSERT INTO cycle_acted (cycle_id) VALUES (%s)", (cid,))
    for who in (ADM, pulse_web.HR):
        page = client.get(url, headers=who).text
        assert re.findall(r'id="acted-note">([^<]+)<', page) == [repo_act_as.NOTE]
