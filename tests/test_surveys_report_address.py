"""The address of a report holds a random key and never a person (migration 0250, `web/report_address.py`); the state of a
report by name is for the HR list of a cycle with the rules of 0190 only. Needs VEILBACK_TEST_PG_DSN; the sweep of the
routes and the sources runs without a database."""
import contextlib
import dataclasses
import html
import pathlib
import re
import uuid

import psycopg
import pytest

import report_addresses
import veilback
from test_surveys_act_as import MASTER, ON
from test_surveys_archive import app_of, browsers, post
from test_surveys_assistant import PG, REVIEWED, both_rules, env, mail, rules  # noqa: F401 (env, rules: fixtures)
from veilback.web import report_address
from veilback.web.web import create_app

needs_db = pytest.mark.skipif(not PG, reason="VEILBACK_TEST_PG_DSN not set")
ANN, BOB = mail("ann"), mail("bob")
WEB = pathlib.Path(veilback.__file__).parent / "web"
NOBODY = "00000000-0000-4000-8000-000000000000"
UNSAID = "Стан бачить лише HR зі списку циклу"


def grant(env, who, scope):  # noqa: F811
    env.db.execute("INSERT INTO directory_grant (email, scope, person_key) VALUES (%s, %s, %s)", (mail(who), scope, "k-" + who))


def as_typed(people):
    """These browsers send an address as it is written, e-mail included."""
    for c in people.values():
        c.as_typed = True
    return people


def same(response):
    """The answer without the address that was asked for."""
    return response.status_code, response.text.replace(response.url.path, "ADDRESS")


# ---- the address
@both_rules
@needs_db
def test_an_old_address_moves_only_a_reader_who_may_open_the_report(env):  # noqa: F811
    cid = env.cycle("published", steps=True)
    people = as_typed(browsers(app_of(env), "ann", "mgr", "hr", "boss", "adm", "exec", "key", "eve"))
    new, old, nobody = report_addresses.path(env.db, cid, ANN), f"/app/reports/{cid}/{ANN}", f"/app/reports/{cid}/none@x.test"
    for who, browser in people.items():
        opens = browser.get(new).status_code == 200
        assert opens is (who in ("ann", "mgr", "hr")), who
        for tail in ("", "/print", "?comments=author"):
            got = browser.get(old + tail)
            if opens:
                assert (got.status_code, got.headers["location"]) == (307, new + tail), (who, tail)
                assert "@" not in got.text + got.headers["location"]
            else:  # as for a person nobody reviews, as for a key nobody has, as for the right key
                answers = [same(browser.get(a + tail)) for a in (old, nobody, f"/app/reports/{cid}/{NOBODY}", new)]
                assert answers[0][0] in (403, 404) and answers == [answers[0]] * 4, (who, tail)
    assert people["ann"].get(old.replace("@", "%40")).status_code == 307


@needs_db
def test_a_form_sent_to_an_old_address_is_not_lost_and_not_a_way_round(env):  # noqa: F811
    cid = env.cycle("published", steps=True, new_rules=False)
    people = as_typed(browsers(app_of(env), "ann", "mgr", "eve"))
    new, old = report_addresses.path(env.db, cid, ANN), f"/app/reports/{cid}/{ANN}"
    link = {"link": "https://notes.example.test/1"}
    moved = post(people["mgr"], old + "/meeting-link", **link)
    assert (moved.status_code, moved.headers["location"]) == (307, new + "/meeting-link")  # 307: the form goes along
    done = post(people["mgr"], moved.headers["location"], **link)
    assert (done.status_code, done.headers["location"]) == (303, new + "?meeting=saved#one-to-one")
    for path in (old, new, f"/app/reports/{cid}/none@x.test"):
        refused = post(people["eve"], path + "/meeting-link", **link)
        assert (refused.status_code, refused.json()) == (403, {"detail": "not allowed"}), path
    assert post(people["ann"], new + "/ack").headers["location"] == new


@needs_db
def test_the_key_is_random_for_every_report_and_says_nothing_about_the_person(env):  # noqa: F811
    first, second = env.cycle("published"), env.cycle("published")
    keys = {(c, w): report_addresses.key(env.db, c, mail(w)) for c in (first, second) for w in REVIEWED}
    assert len(set(keys.values())) == len(keys)  # another one for the same person in another cycle
    assert all(uuid.UUID(k).version == 4 for k in keys.values())
    refs = {str(r["audit_ref"]) for r in env.db.execute("SELECT audit_ref FROM report").fetchall()}
    assert not refs & set(keys.values())  # the journal holds the other id
    hr = browsers(app_of(env), "hr")["hr"]
    assert hr.get(f"/app/reports/{first}/{keys[first, 'ann']}").status_code == 200
    crossed, unknown = hr.get(f"/app/reports/{second}/{keys[first, 'ann']}"), hr.get(f"/app/reports/{second}/{NOBODY}")
    assert same(crossed) == same(unknown) and crossed.status_code == 404
    assert hr.get(f"/app/reports/{first}/{keys[first, 'ann'].upper()}").status_code == 404  # one address, not many
    with env.web() as conn, pytest.raises(psycopg.errors.InsufficientPrivilege):
        conn.execute("UPDATE report SET link_key = gen_random_uuid()")
    readers = env.db.execute("SELECT rolname FROM pg_roles WHERE rolname LIKE 'surveys\\_%%' AND NOT rolsuper "
                             "AND has_column_privilege(rolname, 'report', 'link_key', 'SELECT')", ()).fetchall()
    assert [r["rolname"] for r in readers] == ["surveys_web"]


@needs_db
def test_the_menu_knows_the_own_report_without_an_address(env):  # noqa: F811
    grant(env, "ann", "surveys_hr")
    cid = env.cycle("published", new_rules=False)
    ann = browsers(app_of(env), "ann")["ann"]
    for who, label in ((ANN, "Мій звіт"), (BOB, "Звіти 360°")):
        page = ann.get(report_addresses.path(env.db, cid, who)).text
        links = re.findall(r'<a ([^>]*href="/app/reports(?:\?mine=1)?"[^>]*)>(.*?)</a>', page.split("</nav>")[0] + page.split("<main")[0], re.S)
        current = {re.sub(r"<[^>]+>|\s+", " ", text).strip() for attrs, text in links if "on" in re.findall(r'class="([^"]*)"', attrs + ' class=""')[0].split()}
        assert current == {label}


# ---- the sweep
LINKS = re.compile(r'(?:href|src|action|formaction)="([^"]*)"')
PERSON = re.compile(r"@|%40")


@both_rules
@needs_db
def test_no_page_and_no_redirect_has_a_person_in_an_address(env):  # noqa: F811
    """Every page a reader reaches by following links from the home page on, with a cycle being prepared, a running one, one
    being checked and two with open reports."""
    for stage in ("draft", "launched", "closed", "published", "released"):
        env.cycle(stage, steps=stage != "released")
    wrong, reports, reached = set(), set(), 0
    for who, browser in browsers(app_of(env), "ann", "mgr", "hr", "adm", "exec").items():
        todo, done = ["/app/"], set()
        while todo and len(done) < 300:
            path = todo.pop()
            if path in done or path.startswith("/app/static"):
                continue
            done.add(path)
            got = browser.get(path)
            targets = [got.headers.get("location", ""), got.headers.get("content-disposition", "")]
            if got.headers.get("content-type", "").startswith("text/html"):
                targets += [html.unescape(x) for x in LINKS.findall(got.text)]
            wrong |= {(who, path, t) for t in targets if PERSON.search(t)}
            todo += [t.split("#")[0] for t in targets if t.startswith("/app/")]
        reached += len(done)
        reports |= {p for p in done if p.startswith("/app/reports/") and browser.get(p).status_code == 200}
    assert wrong == set()
    assert reached > 60 and len(reports) > 4 and any(p.endswith("/print") for p in reports)  # the walk did get there


# What the address of a page can hold. A new name is added here after a look at its values: never a person's name or e-mail.
PATH_NAMES = {"cycle_id", "report_key", "share_id", "handle", "area", "group_id", "item_id", "link_id", "template_id",
              "series_id", "page", "step", "path"}
QUERY_NAMES = {"cycle", "tab", "by", "role", "people", "gone", "peers", "skipped_peers", "approver_gone", "proposed", "source",
               "mode", "msg", "c", "page", "comments", "added"}


def test_no_route_takes_a_person_in_its_address():
    app = create_app(dataclasses.replace(ON, share_links=True, team_reports=True, trial=True,
                                         view_as_admins=frozenset({"a@x.test"})),
                     connect=contextlib.nullcontext, master_key=MASTER, msal_app=object())

    def flat(dependant):
        yield dependant
        for d in dependant.dependencies:
            yield from flat(d)

    paths, queries = set(), {}
    for route in app.routes:
        paths |= set(re.findall(r"{(\w+)", getattr(route, "path", "")))
        for d in flat(route.dependant) if hasattr(route, "dependant") else ():
            queries.update({q.name: route.path for q in d.query_params})
    assert "report_key" in paths and paths <= PATH_NAMES, paths - PATH_NAMES
    assert "cycle" in queries and set(queries) <= QUERY_NAMES, {k: v for k, v in queries.items() if k not in QUERY_NAMES}


WHO = r"\b(?:reviewee|reviewer|email|work_email|who|person|display_name|manager|address)\b(?!_)"
IN_TEMPLATE = re.compile(r'(?:href|action|src)="[^"{]*/app/[^"]*\{\{[^}]*' + WHO + r"|\"/app/[^\"]*\"\s*~[^%]*" + WHO + "|urlencode")
IN_PYTHON = re.compile(r"(?:/app/|\bbase\b|\bhere\b|PREFIX|PATH|URL|link|\?)[^\n]*f\"[^\"]*(?:/|=)\{[^}]*" + WHO + r"|\bquote\(")


def test_no_source_builds_an_address_from_a_person():
    """Templates, screens and the jobs that write letters: what is put into an address is an id, a code or a number."""
    assert IN_TEMPLATE.search('<a href="/app/reports/{{ c.id }}/{{ p.reviewee }}">')
    assert IN_PYTHON.search("""link = f"/app/reports/{cid}/{r['reviewee']}\"""")
    wrong = [(f.name, n, line.strip()[:110]) for pattern, files in (
        (IN_TEMPLATE, WEB.rglob("*.html")), (IN_PYTHON, [*WEB.rglob("*.py"), *(WEB.parent / "jobs").glob("*.py")]))
        for f in files for n, line in enumerate(f.read_text(encoding="utf-8").splitlines(), 1) if pattern.search(line)]
    assert wrong == []
    assert report_address.path("c", "k") == "/app/reports/c/k"


# ---- who has no report is for the HR list only
def without(env, cid, who):  # noqa: F811
    """Nobody answered about this person: the job made no report. Their forms had gone out, like everybody else's."""
    env.db.execute("DELETE FROM report WHERE cycle_id = %s AND reviewee = %s", (cid, mail(who)))


def closed(env, **kw):  # noqa: F811
    """A closed cycle whose forms all went out (`env.cycle` launches with lists of peers nobody approved)."""
    cid = env.cycle("closed", steps=True, **kw)
    with env.db.transaction():
        env.db.execute("SET LOCAL session_replication_role = replica")
        env.db.execute("UPDATE participant SET approved = true WHERE cycle_id = %s", (cid,))
    return cid


def rows(page) -> list[tuple]:
    table = page.split('id="report-states"')[1].split("</table>")[0]
    return re.findall(r'<tr><td><b>([^<]+)</b></td><td><span class="chip[^"]*">([^<]+)</span>', table)


@needs_db
def test_outside_the_hr_list_nothing_tells_who_has_no_report(env):  # noqa: F811
    grant(env, "boss", "surveys_hr")
    cid = closed(env, new_rules=True)
    env.db.execute("INSERT INTO published_counts (cycle_id, destroyed) VALUES (%s, 8)", (cid,))
    people = browsers(app_of(env), "hr", "boss", "adm")
    tab, results = f"/app/admin/cycles/{cid}/reports", f"/app/results?tab=rel&cycle={cid}"

    def pages(who):
        return [people[who].get(p).text for p in (tab, tab + "?state=none", results)]

    whole = {who: pages(who) for who in ("boss", "adm")}
    without(env, cid, "ann")
    for who in ("boss", "adm"):  # off the list: the same pages to the letter, whether Ann has a report or not
        assert pages(who) == whole[who], who
        assert rows(whole[who][0]) == rows(whole[who][1]) == [(name, UNSAID) for name in ("Ann", "Bob", "Cat", "Dan")], who
        assert "Звіту немає" not in "".join(whole[who]) and "Bob" not in whole[who][2], who
    assert dict(rows(people["hr"].get(tab).text)) == {"Ann": "Звіту немає", "Bob": "На перевірці", "Cat": "На перевірці",
                                                      "Dan": "На перевірці"}
    listed = people["hr"].get(results).text
    assert "<td>Bob" in listed and 'id="report-unsaid"' not in listed and 'id="openings"' in listed

    # a step by name would answer differently for Ann and for Bob: refused before anything is looked up
    for who in ("ann", "bob", "nobody"):
        for path, data in (("/app/results/check", {"cycle": str(cid), "reviewee": [mail(who)]}),
                           ("/app/results/release", {"cycle": str(cid), "reviewee": mail(who)}),
                           (f"/app/reports/{cid}/{mail(who)}/check", {"action": "mark"})):
            assert post(people["boss"], path, **data).status_code == 403, (who, path)
    # all together works and says no number
    done = post(people["boss"], "/app/results/check", cycle=str(cid), all="1")
    assert done.headers["location"] == f"/app/results?tab=rel&cycle={cid}&saved=1"
    marked = env.db.execute("SELECT count(*) AS n FROM report WHERE cycle_id = %s AND checked_at IS NOT NULL", (cid,)).fetchone()
    assert marked["n"] == 3
    asked = post(people["boss"], "/app/results/release", cycle=str(cid), all="1").text
    assert 'id="release-confirm"' in asked and "Буде відкрито всі перевірені звіти." in asked and "звітів:" not in asked
    assert post(people["boss"], "/app/results/release", cycle=str(cid), all="1", confirm="1").status_code == 303
    for who in ("boss", "adm"):  # open for the others, and still one text for everybody
        assert {state for _, state in rows(pages(who)[0])} == {UNSAID}, who
    assert post(people["adm"], "/app/results/check", cycle=str(cid), all="1").status_code == 403


@needs_db
def test_the_place_on_the_hr_list_needs_the_right_today(env):  # noqa: F811
    cid = closed(env, new_rules=True)
    without(env, cid, "ann")
    people = browsers(app_of(env), "hr", "adm")
    url = f"/app/admin/cycles/{cid}/reports"
    assert "Звіту немає" in people["hr"].get(url).text
    # the administrator of the cycle is put on its HR list, without the right
    with env.db.transaction():
        env.db.execute("SET LOCAL session_replication_role = replica")
        env.db.execute("INSERT INTO cycle_hr_viewer (cycle_id, person_key) VALUES (%s, 'k-adm')", (cid,))
    assert {state for _, state in rows(people["adm"].get(url).text)} == {UNSAID}


@needs_db
def test_an_older_cycle_keeps_its_states(env):  # noqa: F811
    cid = closed(env, new_rules=False)
    without(env, cid, "ann")
    people = browsers(app_of(env), "hr", "adm")
    url = f"/app/admin/cycles/{cid}/reports"
    assert dict(rows(people["hr"].get(url).text))["Ann"] == "Звіту немає"
    assert [name for name, _ in rows(people["adm"].get(url).text)] == ["Bob", "Cat", "Dan"]
    assert 'id="report-unsaid"' not in people["adm"].get(f"/app/results?tab=rel&cycle={cid}").text
