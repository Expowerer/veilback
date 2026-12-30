"""0.1.18 fixes: the question of the participants step stands where the person pressed; a test cycle whose reports an
upgrade removed says so; SURVEYS_TEST_FILL; the made-up participant screens of an admin."""
import re
import uuid

import pytest

from veilback.web.settings import load_settings
from test_surveys_people import C, N, O, Y, app_on, clean, parts, post, selected, signed  # noqa: F401  (fixtures)
from test_surveys_run_mode import BASE, REAL_ENV
from test_surveys_testkeys import conns, db, dbname  # noqa: F401  (module fixtures)
from test_surveys_view_as import DEV, SETTINGS, csrf_of, make, msal, sign_in  # noqa: F401  (fixtures)


def anchored(page, button_value, name="action"):
    """The fragment the button posts to."""
    found = re.search(rf'formaction="[^"]*#([\w-]+)" name="{name}" value="{button_value}', page)
    return found[1] if found else None


def question_at(page):
    """(the question's text, what follows it) for the one element the fragment scrolls to and focuses."""
    assert page.count('id="confirm-remove"') == 1 and 'id="confirm-remove" tabindex="-1"' in page
    return page.split('id="confirm-remove"', 1)[1]


@db
def test_every_question_of_the_participants_step_stands_at_the_button_and_takes_focus(clean, dbname):  # noqa: F811
    y = signed(app_on(dbname), Y)
    cid = post(y, "/app/admin/cycles", name="Anchor").headers["location"].rsplit("/", 1)[1]
    url = f"/app/admin/cycles/{cid}/people"
    sel = selected(post(y, url, action="list", text=f"{O}, {N}", op="add"))
    assert post(y, url, action="commit", sel=sel).status_code == 303
    page = y.get(f"/app/admin/cycles/{cid}").text
    assert anchored(page, "remove_selected") == anchored(page, "remove_all") == "confirm-remove"
    assert anchored(page, "", "one") == "confirm-remove"

    # removals: the question stands right above the table they were pressed in, after the «add» block
    for data in ({"action": "remove_all"}, {"action": "remove_selected", "tick": O}):
        asked = post(y, url, **data).text
        after = question_at(asked)
        assert after.index("Так, прибрати") < after.index('id="outlook"') and 'id="selection"' not in after
    # nothing ticked: the warning is at the same place
    assert "Нікого не позначено." in question_at(post(y, url, action="remove_selected").text).split('id="outlook"')[0]
    # one person is removed at once: the way back stands at the same place
    assert 'id="removed"' in question_at(post(y, url, one=O).text).split('id="outlook"')[0]
    post(y, url, action="restore", reviewee=O, restore_type=["self", "manager"])

    # the whole company on top: the question stands right above the «add» button
    sel = selected(post(y, url, action="everyone", op="add"))
    again = post(y, url, action="everyone", op="add").text
    assert 'value="commit" formaction="' + url + '#confirm-remove"' in again
    asked = post(y, url, action="commit", sel=sel, everyone="1").text
    assert question_at(asked).index("Так, додати") < question_at(asked).index('id="selection"')
    assert 'id="sec-people"' not in question_at(asked)

    # the other sections post back to themselves and show their own warning there
    for data, anchor in ((dict(action="block", op="add"), "sec-block"), (dict(action="departments"), "sec-departments")):
        section = post(y, url, **data).text.split(f'id="{anchor}"', 1)[1].split("</details>", 1)[0]
        assert 'id="people-msg"' in section and f'action="{url}#{anchor}"' in section
    for anchor in ("sec-everyone", "groups", "sec-people"):
        assert f'action="{url}#{anchor}"' in page or anchor == "groups" and f'href="/app/admin/groups"' in page
        assert f'id="{anchor}"' in page


@db
def test_a_cycle_whose_reports_an_upgrade_removed_says_so_and_offers_no_publication(clean, dbname):  # noqa: F811
    admin = clean[0]

    def finished(name, status, received, rejected):
        with admin.transaction():
            admin.execute("SET LOCAL session_replication_role = replica")
            cid = admin.execute("INSERT INTO cycle (name, status) VALUES (%s, %s) RETURNING id", (name, status)).fetchone()[0]
            admin.execute("INSERT INTO published_counts (cycle_id, received, destroyed, rejected) VALUES (%s, %s, %s, %s)",
                          (cid, received, received, rejected))
        return cid

    gone = finished("TEST gone", "released", 3, 0)
    closed = finished("TEST closed gone", "closed", 3, 0)
    empty = finished("TEST nobody answered", "closed", 2, 2)
    y = signed(app_on(dbname), Y)
    said = "прибрано під час оновлення системи"
    for url in (f"/app/admin/cycles/{gone}", f"/app/results?tab=rel&cycle={gone}", "/app/reports"):
        page = y.get(url).text
        assert said in page and "TEST gone" in page and f"/app/admin/cycles/{gone}/archive" not in page, url
        assert "Далі: публікація" not in page and "Завершити публікацію" not in page
    page = y.get("/app/reports").text  # one short line for all of them
    assert page.count(said) == 1 and "TEST closed gone" in page
    page = y.get(f"/app/admin/cycles/{closed}").text
    assert said in page and "notify-closed" not in page
    assert said not in y.get(f"/app/admin/cycles/{empty}").text


def test_test_fill_is_off_by_default_and_refused_in_real_mode():
    for mode in ("test", "dev"):
        env = {**BASE, "SURVEYS_RUN_MODE": mode}
        if mode == "dev":
            env = {**REAL_ENV, "SURVEYS_RUN_MODE": mode}
        assert load_settings(env).test_fill is False
        assert load_settings({**env, "SURVEYS_TEST_FILL": "1"}).test_fill is True
        assert load_settings({**env, "SURVEYS_TEST_FILL": "yes"}).test_fill is False
    with pytest.raises(RuntimeError, match="SURVEYS_TEST_FILL=1 refused"):
        load_settings({**REAL_ENV, "SURVEYS_TEST_FILL": "1"})


def test_test_fill_off_on_dev_has_no_route(msal):  # noqa: F811
    c = make(msal, DEV)
    sign_in(c, msal, "ann@x.test")
    for path in ("fake-fill", "fake-fill-others"):
        r = c.post(f"/app/admin/progress/{uuid.uuid4()}/{path}", data={"csrf": csrf_of(c), "share": "70"})
        assert r.status_code == 404
    r = c.post(f"/app/pulse/waves/{uuid.uuid4()}/fake-fill", data={"csrf": csrf_of(c)})
    assert r.status_code == 404


@db
def test_the_participant_screens_are_made_up_read_only_and_for_the_admin(clean, dbname):  # noqa: F811
    app = app_on(dbname)
    y = signed(app, Y)
    for page, mark in (("home", "Форми до заповнення"), ("reviews", "Мої оцінювання"), ("form", "Виконує домовленості"),
                       ("report", "Олена Приклад")):
        r = y.get(f"/app/admin/participant-screens/{page}")
        body = r.text.split("<main", 1)[1]
        assert r.status_code == 200 and mark in body and 'id="sample-bar"' in body, page
        assert "<form" not in body, page  # read only
        assert 'href="/app/admin/cycles"' not in r.text.split("<main", 1)[0]  # the menu of a person without a role
    assert y.get("/app/admin/participant-screens/nothing").status_code == 404
    y.cookies.set("sv-lang", "en")
    for page in ("home", "reviews", "form", "report"):
        english = y.get(f"/app/admin/participant-screens/{page}").text.split("<main", 1)[1]
        assert "Olena Sample" in english or "Keeps agreements" in english, page
    assert signed(app, O).get("/app/admin/participant-screens").status_code == 403
