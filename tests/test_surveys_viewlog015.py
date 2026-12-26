"""Second security review of 0.1.15: what the CSV / print view may carry from an earlier cycle, and what the view log
(0096) records: the comparison, a renamed person's report on the team page, «view as» of the person themself. The
database tests need a scratch Postgres."""
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.responses import HTMLResponse

from conftest import REAL_RECORD
from sealed import sealed
from veilback.web import repo_report, repo_viewlog
from veilback.web.screens import report as rs, report_export, team
from test_surveys_answer_form import client, form_url, setting  # noqa: F401
from test_surveys_testkeys import conns, db, dbname  # noqa: F401  (fixtures)
from test_surveys_view_as import ADMIN, make, msal, sign_in, start  # noqa: F401

PATH = "/app/reports/{cycle_id}/{report_key}"


def request(view_as=False):
    session = {"view_as": {"email": "x"}, "email": ADMIN} if view_as else {}
    return SimpleNamespace(session=session, state=SimpleNamespace(), query_params={}, app=SimpleNamespace(state=SimpleNamespace()))


def payload(mean):
    cell = {"shown": True, "mean": mean, "n": 4}
    return {"questions": [{"question": "q1", "groups": {"peer": cell}, "average": cell, "comments": {}}],
            "total": {"groups": {"peer": cell}, "average": cell}}


def seed(admin, name, month, level="full", mean=4.0):
    with admin.transaction():
        admin.execute("SET LOCAL session_replication_role = replica")
        cid = admin.execute("INSERT INTO cycle (name, status, launched_at, report_access_level) "
                            "VALUES (%s, 'released', make_date(2026, %s, 1), %s) RETURNING id",
                            (name, month, level)).fetchone()[0]
        admin.execute("INSERT INTO cycle_question (cycle_id, position, question_id, text) VALUES (%s, 1, 'q1', 'Same')",
                      (cid,))
        admin.execute("INSERT INTO report (cycle_id, reviewee, reviewee_person, access_manager_person, payload, "
                      "released_at) VALUES (%s, 'ann@x.test', 'p-ann', 'p-mgr', %s, now())",
                      (cid, sealed(admin, cid, "ann@x.test", payload(mean))))
    return cid


@pytest.fixture(scope="module")
def people(conns):  # noqa: F811
    """ann was renamed after the reports were made: they still hold the old address."""
    for key, address, manager in (("p-ann", "ann.new@x.test", "mgr@x.test"), ("p-mgr", "mgr@x.test", None),
                                  ("p-hr", "hr@x.test", None)):
        conns[0].execute("INSERT INTO directory (person_key, work_email, display_name, manager_email) "
                         "VALUES (%s, %s, %s, %s)", (key, address, key, manager))
    return conns


def rows(admin, cid):
    return admin.execute("SELECT actor, detail FROM cycle_audit WHERE action = 'report_view' AND cycle_id = %s",
                         (cid,)).fetchall()


def open_report(web, monkeypatch, cid, who, scopes=(), tail="", req=None):
    """(template context, response) of the report page or one of its exports."""
    app, got = FastAPI(), {}

    def respond(_req, _name, ctx, **_k):
        got.update(ctx)
        response = HTMLResponse("<head></head>")
        response.context = ctx
        return response

    monkeypatch.setattr(rs.templates, "TemplateResponse", respond)
    monkeypatch.setattr(rs, "csrf_token", lambda r: "t")
    monkeypatch.setattr(rs, "receipt_context", lambda *a: {})
    rs.register(app, SimpleNamespace(get_scopes=lambda c, e: set(scopes)), repo_report, lambda: web, lambda: who)
    report_export.register(app, lambda: web, lambda: who)
    endpoint = next(r.endpoint for r in app.routes if getattr(r, "path", "") == PATH + tail and "GET" in r.methods)
    return got, endpoint(cycle_id=cid, reviewee="ann@x.test", request=req or request(), email=who, conn=web)


@db
def test_team_page_logs_the_report_of_a_renamed_person(people, monkeypatch):
    admin, web, _ = people
    cid = seed(admin, "renamed", 1)
    app, got = FastAPI(), {}
    team.register(app, lambda: web, lambda: "mgr@x.test", False)
    monkeypatch.setattr(team, "csrf_token", lambda r: "t")
    monkeypatch.setattr(team.templates, "TemplateResponse", lambda req, name, ctx, **k: got.update(ctx) or "ok")
    page = next(r.endpoint for r in app.routes if getattr(r, "path", "") == "/app/team")
    page(request=request(), email="mgr@x.test", conn=web)
    assert got["reports"][0]["avg"]["text"] == "4.0"
    assert [r[0] for r in rows(admin, cid)] == ["mgr@x.test"]


@db
def test_an_address_without_a_report_fails_and_writes_nothing(people):
    admin, web, _ = people
    cid = seed(admin, "unknown", 2)
    with pytest.raises(LookupError):
        REAL_RECORD(web, request(), "mgr@x.test", cid, ["ann@x.test", "ann.new@x.test"], repo_viewlog.TEAM)
    assert rows(admin, cid) == []
    REAL_RECORD(web, request(), "ann.new@x.test", cid, ["ann@x.test"], repo_viewlog.PAGE)  # own report: no row, no error
    for _ in range(2):  # a repeat counts once
        REAL_RECORD(web, request(), "mgr@x.test", cid, ["ANN@x.test"], repo_viewlog.PAGE)
    assert len(rows(admin, cid)) == 1
    REAL_RECORD(web, request(), "hr@x.test", cid, ["ann@x.test"], repo_viewlog.CALIBRATION)
    lines = {(r["who"], r["person"], r["screen"]) for r in repo_viewlog.openings(web, cid)}  # what HR sees
    assert lines == {("p-mgr", "p-ann", "Звіт"), ("p-hr", "p-ann", "Таблиця оцінок")}


@db
@pytest.mark.parametrize("who,scopes,month", [("hr@x.test", {"surveys_hr"}, 3), ("mgr@x.test", set(), 5)])
def test_the_comparison_opens_a_row_for_the_earlier_report(people, monkeypatch, who, scopes, month):
    admin, web, _ = people
    old, new = seed(admin, "old " + who, month, mean=2.1), seed(admin, "new " + who, month + 1)
    ctx, _ = open_report(web, monkeypatch, new, who, scopes)
    assert ctx["view"]["trend"]["sections"][0]["rows"][0]["before"] == "2.1"
    assert len(rows(admin, new)) == 1
    [(actor, detail)] = rows(admin, old)
    assert actor == who and "report 360 comparison; report " in detail


@db
def test_own_comparison_is_not_logged(people, monkeypatch):
    admin, web, _ = people
    old, new = seed(admin, "own old", 7), seed(admin, "own new", 8)
    ctx, _ = open_report(web, monkeypatch, new, "ann.new@x.test")
    assert ctx["view"]["trend"] and rows(admin, old) == [] and rows(admin, new) == []


@db
@pytest.mark.parametrize("level,month", [("view", 9), ("share", 11), (None, 1)])
def test_an_earlier_cycle_below_full_is_left_out_of_csv_and_print(people, monkeypatch, level, month):
    admin, web, _ = people
    name = f"EARLIER-{level}"
    old = seed(admin, name, month, level=level or "full", mean=1.7)
    new = seed(admin, f"LATER-{level}", month + 1)
    if level is None:  # a row without the level counts as not full
        real = repo_report.earlier_report
        monkeypatch.setattr(repo_report, "earlier_report",
                            lambda *a: {k: v for k, v in real(*a).items() if k != "report_access_level"})
    ctx, _ = open_report(web, monkeypatch, new, "mgr@x.test")  # on screen it stays, marked as not for the printer
    assert ctx["view"]["trend"]["cycle_name"] == name and ctx["trend_printable"] is False
    ctx, csv = open_report(web, monkeypatch, new, "mgr@x.test", tail="/export.csv")
    text = csv.body.decode("utf-8-sig")
    assert ctx["view"]["trend"] is None and name not in text and "1,7" not in text
    ctx, _ = open_report(web, monkeypatch, new, "mgr@x.test", tail="/print")
    assert ctx["view"]["trend"] is None
    admin.execute("DELETE FROM cycle_audit WHERE cycle_id = %s", (old,))


@db
def test_an_earlier_cycle_at_full_is_exported(people, monkeypatch):
    admin, web, _ = people
    seed(admin, "FULL-OLD", 3, mean=1.3)
    new = seed(admin, "FULL-NEW", 4)
    ctx, csv = open_report(web, monkeypatch, new, "mgr@x.test", tail="/export.csv")
    assert ctx["trend_printable"] is True and "1,3" in csv.body.decode("utf-8-sig")


@db
def test_view_as_of_the_person_themself_leaves_their_address_out(people, monkeypatch):
    admin, web, _ = people
    cid = seed(admin, "view as", 6)
    open_report(web, monkeypatch, cid, "ann.new@x.test", tail="/export.csv", req=request(view_as=True))
    [(actor, detail)] = rows(admin, cid)
    assert actor == ADMIN and detail.endswith("; view-as")
    other = seed(admin, "view as other", 7)  # someone else's view is named as before
    open_report(web, monkeypatch, other, "mgr@x.test", tail="/export.csv", req=request(view_as=True))
    assert rows(admin, other)[0][1].endswith("; view-as mgr@x.test")


def test_view_as_cannot_open_the_decline_confirm_address(setting, msal):  # noqa: F811
    c = make(msal)
    sign_in(c, msal, ADMIN)
    url = form_url()
    assert start(c, "ann@x.test").status_code == 303
    assert c.get(url).status_code == 200  # the form itself is shown under «view as»
    assert c.get(f"{url}/decline").status_code == 404
