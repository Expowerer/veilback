"""The retest fixes of 0.1.20: another administrator's draft is as unknown as none, one menu on every page, nothing asks
for an answer after the deadline, the number of forms does not drop at the launch."""
import datetime as dt
import re
import uuid

import pytest

from veilback.web import cycle_access
from veilback.web.screens import people as people_step
from test_surveys_archive import answer, app_of, browsers, needs_db, post
from test_surveys_assistant import env, mail  # noqa: F401  (fixtures)

HTML = {"accept": "text/html"}
QUERIES = ["/app/results?cycle={c}", "/app/results?tab=rel&cycle={c}", "/app/results?tab=cal&cycle={c}",
           "/app/results/export.csv?cycle={c}", "/app/heatmap?cycle={c}", "/app/heatmap?tab=nine&cycle={c}",
           "/app/heatmap?tab=nb&cycle={c}", "/app/heatmap?tab=sum&cycle={c}", "/app/nominate?cycle={c}",
           "/app/admin/templates?cycle={c}", "/app/admin/progress?cycle={c}",
           "/app/unlock?cycle={c}", "/app/admin/support?cycle={c}", "/app/team?cycle={c}", "/app/team/report?cycle={c}"]


def grant(env, who, scope):  # noqa: F811
    env.db.execute("INSERT INTO directory_grant (email, scope, person_key) VALUES (%s, %s, %s)", (mail(who), scope, "k-" + who))


def draft_of_adm(env):  # noqa: F811
    cid = env.cycle("draft")
    env.db.execute("INSERT INTO cycle_admin (cycle_id, person_key, owner, added_by) VALUES (%s, 'k-adm', true, '')", (cid,))
    return cid


@needs_db
@pytest.mark.parametrize("who,scopes", [("hr", ()), ("exec", ()), ("eve", ()), ("box", ("surveys_admin",)),
                                        ("cat", ("surveys_admin", "surveys_hr"))])
def test_another_administrators_draft_answers_like_an_unknown_id(env, who, scopes):  # noqa: F811  (R4, R5)
    for scope in scopes:
        grant(env, who, scope)
    cid, unknown = draft_of_adm(env), uuid.uuid4()
    app = app_of(env)
    pages = [r.path for r in app.routes if "GET" in getattr(r, "methods", ()) and "{cycle_id}" in r.path
             and isinstance(cycle_access.ROUTES.get(r.path), frozenset) and r.path.count("{") == 1]
    assert "/app/admin/cycles/{cycle_id}/reports" in pages and "/app/admin/manage/{cycle_id}" in pages
    client = browsers(app, who)[who]
    series = env.db.execute("INSERT INTO pulse_series (name, template_code, created_by) VALUES ('P', 'enps', '') RETURNING id").fetchone()["id"]
    wave = env.db.execute("INSERT INTO cycle (name, kind, status) VALUES ('zzWAVE', 'pulse', 'draft') RETURNING id").fetchone()["id"]
    env.db.execute("INSERT INTO pulse_wave (cycle_id, series_id, wave_no, closes_on) VALUES (%s, %s, 1, '2030-01-01')", (wave, series))
    env.db.execute("INSERT INTO cycle_admin (cycle_id, person_key, owner, added_by) VALUES (%s, 'k-adm', true, '')", (wave,))
    for path in [p.replace("{cycle_id}", "{c}") for p in pages if p.startswith("/app/pulse/waves/")]:
        got, none = (answer(client.get(path.format(c=i)), i) for i in (wave, unknown))
        assert got == none, path
    for path in [p.replace("{cycle_id}", "{c}") for p in pages] + QUERIES:
        got, none = (answer(client.get(path.format(c=i)), i) for i in (cid, unknown))
        assert got == none, path


@needs_db
def test_the_menu_of_a_refused_post_is_the_menu_of_the_page(env):  # noqa: F811  (R2, R9)
    hr = browsers(app_of(env), "hr")["hr"]

    def menu(page):
        return re.findall(r'href="([^"]*)"', page.split('<aside class="side"', 1)[1].split("</aside>", 1)[0])

    shown = hr.get("/app/results").text
    stale = hr.post("/app/results/check", data={"csrf": "old"}, headers=HTML)
    assert stale.status_code == 403 and 'href="/app/team"' not in stale.text
    assert menu(stale.text) == menu(shown)


@needs_db
def test_after_the_deadline_nothing_asks_to_answer_remind_add_or_take_back(env):  # noqa: F811  (R10-R13)
    env.new_rules = True
    grant(env, "hr", "surveys_admin")
    cid = env.cycle("launched")
    env.db.execute("INSERT INTO cycle_admin (cycle_id, person_key, owner, added_by) VALUES (%s, 'k-hr', true, '')", (cid,))
    env.db.execute("ALTER TABLE participant DISABLE TRIGGER USER")  # with no peer list the launch holds every form
    env.db.execute("INSERT INTO participant (cycle_id, reviewer, reviewee, role, approved) VALUES (%s, %s, %s, 'peer', true)",
                   (cid, mail("bob"), mail("ann")))
    env.db.execute("UPDATE participant SET approved = true WHERE cycle_id = %s", (cid,))
    env.db.execute("ALTER TABLE participant ENABLE TRIGGER USER")
    who = browsers(app_of(env), "bob", "hr")
    bob, hr = who["bob"], who["hr"]

    def closes(offset):
        env.db.execute("ALTER TABLE cycle DISABLE TRIGGER USER")  # the deadline is moved by its own screen
        env.db.execute("UPDATE cycle SET closes_at = now() + %s WHERE id = %s", (offset, cid))
        env.db.execute("ALTER TABLE cycle ENABLE TRIGGER USER")

    def shown():
        progress = hr.get(f"/app/admin/progress/{cid}").text
        return ("btn sm primary" in bob.get("/app/reviews").text, f"/progress/{cid}/remind" in progress,
                'id="add-after-launch"' in hr.get(f"/app/admin/cycles/{cid}").text)

    closes(dt.timedelta(days=2))
    assert shown() == (True, True, True)
    rows = bob.get("/app/reviews").text.split("<tr>")
    peer = next(r for r in rows if "Ann" in r).split('href="')[1].split('"')[0].split("#")[0].split("?")[0]
    assert post(bob, peer + "/decline").status_code == 303
    closes(dt.timedelta(hours=-1))
    assert shown() == (False, False, False)
    refused = hr.post(f"/app/admin/progress/{cid}/remind", data={"csrf": hr.csrf}, headers=HTML)
    assert refused.status_code == 409 and "Дедлайн минув" in refused.text
    assert env.db.execute("SELECT count(*) AS n FROM notify_request").fetchone()["n"] == 0
    assert post(bob, peer + "/take-back").status_code == 409


@needs_db
def test_the_preview_of_an_undecided_draft_names_no_reader(env):  # noqa: F811  (R7)
    cid = draft_of_adm(env)
    env.db.execute("UPDATE cycle SET report_access_level = 'view' WHERE id = %s", (cid,))
    adm = browsers(app_of(env), "adm")["adm"]
    page = adm.get(f"/app/admin/cycles/{cid}/preview").text
    assert "ще не вирішено" in page and "керівник і HR бачитимуть" not in page


def test_a_form_held_for_a_waiting_list_is_counted():  # R8
    def row(reviewer, role, approved):
        return {"reviewee": "a@x.test", "reviewee_name": "A", "reviewer": reviewer, "reviewer_name": reviewer,
                "role": role, "approved": approved, "outside": False}

    class Data:
        def __init__(self, approved):
            self.held = [row("a@x.test", "self", approved), row("m@x.test", "manager", approved)]

        def directory(self, conn):
            return []

        def rows(self, conn, cycle_id):
            return self.held

    def total(approved):
        shown = people_step.context(Data(approved), None, {"id": 1, "status": "launched", "reviewer_mode": "self"})
        return shown["forms"], shown["answering"]

    assert total(True) == total(False) == (2, 2)
