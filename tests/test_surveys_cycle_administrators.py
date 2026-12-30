"""0207: an administrator sees and manages only their own cycles. The rule over a real Postgres, then every route that
takes a cycle: another administrator's cycle answers like a cycle that does not exist. A new route that takes a cycle
fails `test_every_route_that_takes_a_cycle_says_what_the_admin_right_is_worth` until it is listed."""
import contextlib
import dataclasses
from datetime import date
import inspect
import pathlib
import re
import uuid

import pytest
from fastapi.testclient import TestClient

import veilback
from older_cycle import decided
from veilback.web import cycle_access, repo_copy, repo_cycles, repo_pulse
from veilback.web.web import create_app
from test_surveys_cycle_setup import SETTINGS
from test_surveys_testkeys import conns, db, dbname  # noqa: F401  (fixtures)
from test_surveys_web_shell import STATE, FakeMsal, FakeRepo

ADA, BEA, HANA = "ann@x.test", "bea@x.test", "hana@x.test"  # ann@x.test is who the fake sign-in returns
SECRET = "TEST only for Bea"


def apps(web, repo, msal=None):
    """The app in every configuration that registers different routes."""
    for extra in ({"test_mode": True}, {"dev_test_launch": True, "test_fill": True}, {}):
        yield create_app(dataclasses.replace(SETTINGS, **extra), connect=lambda: contextlib.nullcontext(web), repo=repo,
                         msal_app=msal or FakeMsal())


def takes_a_cycle(route) -> bool:
    return bool(re.search(r"\{cycle_id\}|\{series_id\}", route.path)
                or re.search(r"cycle_id|\bcycle\b|\"source\"", inspect.getsource(route.endpoint)))


def test_every_route_that_takes_a_cycle_says_what_the_admin_right_is_worth():
    seen, unlisted = set(), set()
    for app in apps(None, FakeRepo()):
        for route in app.routes:
            if not hasattr(route, "dependant"):
                continue
            seen.add(route.path)
            if takes_a_cycle(route) and route.path not in cycle_access.ROUTES:
                unlisted.add(route.path)
    assert not unlisted, f"list them in web/cycle_access.py ROUTES: {sorted(unlisted)}"
    assert not set(cycle_access.ROUTES) - seen, "routes that are gone"


def test_every_new_cycle_stores_who_created_it():
    root = pathlib.Path(veilback.__file__).parent
    inserts = [(p.name, m.group(0)) for p in root.rglob("*.py")
               for m in re.finditer(r"INSERT INTO cycle \(.{0,200}", p.read_text(encoding="utf-8"), re.S)]
    assert len(inserts) >= 3 and not [name for name, text in inserts if "created_by" not in text], inserts


# --- database
def people(admin):
    admin.execute("DELETE FROM directory_grant")
    admin.execute("DELETE FROM directory")
    for email, scope in ((ADA, "surveys_admin"), (BEA, "surveys_admin"), (HANA, "surveys_hr"), ("cy@x.test", None)):
        key = "k-" + email.split("@")[0]
        admin.execute("INSERT INTO directory (work_email, display_name, person_key) VALUES (%s, %s, %s)",
                      (email, email.split("@")[0], key))
        if scope:
            grant(admin, email, scope)
        if scope == "surveys_admin":
            grant(admin, email, "surveys_pulse")


def grant(admin, email, scope="surveys_admin"):
    admin.execute("INSERT INTO directory_grant (email, scope, person_key) VALUES (%s, %s, %s)",
                  (email, scope, "k-" + email.split("@")[0]))


def revoke(admin, email):
    admin.execute("DELETE FROM directory_grant WHERE email = %s", (email,))


def ask(web, sql, *params):
    return web.execute(f"SELECT {sql} AS r", params).fetchone()["r"]


def test_the_rule_the_owner_the_last_administrator_and_the_cycle_nobody_has(conns):  # noqa: F811
    admin, web, _ = conns
    people(admin)
    cid = repo_cycles.create_draft(web, "TEST mine", ADA)
    old = admin.execute("INSERT INTO cycle (name) VALUES (%s) RETURNING id", ("TEST from before",)).fetchone()[0]  # no creator recorded
    who = lambda c: {e for e in (ADA, BEA, HANA) if cycle_access.administers(web, e, c)}  # noqa: E731
    assert who(cid) == {ADA} and who(old) == {ADA, BEA} and who(uuid.uuid4()) == set()
    assert repo_copy.copy_cycle(web, cid, "TEST copy", "none", BEA, 5, False)["id"] in cycle_access.administered(web, BEA)

    assert ask(web, "add_cycle_admin(%s, %s, %s)", cid, BEA, "k-bea") == "not_allowed"  # only the owner
    assert ask(web, "add_cycle_admin(%s, %s, %s)", cid, HANA, "k-bea") == "not_allowed"  # HR only when stuck
    assert ask(web, "add_cycle_admin(%s, %s, %s)", cid, ADA, "k-cy") == "no_right"
    assert ask(web, "remove_cycle_admin(%s, %s, %s)", cid, ADA, "k-ann") == "last"
    assert ask(web, "add_cycle_admin(%s, %s, %s)", cid, ADA, "k-bea") == "ok" and who(cid) == {ADA, BEA}
    assert ask(web, "remove_cycle_admin(%s, %s, %s)", cid, BEA, "k-ann") == "not_allowed"  # added, not the owner
    assert ask(web, "take_over_cycle(%s, %s)", cid, BEA) == "not_allowed"  # it has administrators

    revoke(admin, ADA)  # the owner loses the right: HR may name administrators, the added one stays
    assert who(cid) == {BEA} and not ask(web, "cycle_without_administrator(%s)", cid)
    assert ask(web, "may_manage_cycle_admins(%s, %s)", HANA, cid)
    revoke(admin, BEA)
    assert who(cid) == set() and [c["name"] for c in cycle_access.without_administrator(web)] == ["TEST copy", "TEST mine"]
    grant(admin, BEA)
    revoke(admin, BEA)
    grant(admin, "cy@x.test")
    assert ask(web, "take_over_cycle(%s, %s)", cid, "cy@x.test") == "ok"
    grant(admin, ADA)
    grant(admin, BEA)
    assert who(cid) == {ADA, BEA} and cycle_access.administers(web, "cy@x.test", cid)  # the old rows work again
    page_rows = admin.execute("SELECT person_key, owner FROM cycle_admin WHERE cycle_id = %s ORDER BY 1", (cid,)).fetchall()
    assert page_rows == [("k-ann", False), ("k-bea", False), ("k-cy", True)]

    assert ask(web, "take_over_cycle(%s, %s)", old, BEA) == "ok" and who(old) == {BEA}
    log = [r["action"] for r in web.execute("SELECT action FROM cycle_change WHERE cycle_id = %s ORDER BY id", (cid,))]
    assert log == ["admin_add", "admin_take"]
    with pytest.raises(Exception, match="creator of a cycle is fixed"):
        admin.execute("UPDATE cycle SET created_by = 'k-bea' WHERE id = %s", (cid,))
    letters = {r[0] for r in admin.execute("SELECT email FROM cycle_admin_recipients(%s)", (old,)).fetchall()}
    assert letters == {BEA}
    revoke(admin, BEA)  # nobody holds the right for this cycle: its reminders go to HR
    assert {r[0] for r in admin.execute("SELECT email FROM cycle_admin_recipients(%s)", (old,)).fetchall()} == {HANA}


def signed_in(app):
    client = TestClient(app, base_url="https://surveys.test", follow_redirects=False)
    client.get("/app/login")
    client.get("/app/auth/callback", params={"code": "c", "state": STATE})
    return client


def test_who_has_no_record_in_the_directory_is_told_why_no_cycle_is_created(conns):  # noqa: F811
    admin, web, _ = conns
    people(admin)
    admin.execute("DELETE FROM directory WHERE work_email = %s", (ADA,))
    count = "SELECT count(*) FROM cycle"
    before = admin.execute(count).fetchone()[0]
    repo = FakeRepo()
    repo.scopes = {ADA: {"surveys_admin"}}
    client = signed_in(list(apps(web, repo))[1])
    csrf = re.search(r'name="csrf" value="([^"]+)"', client.get("/app/admin/cycles").text).group(1)
    r = client.post("/app/admin/cycles", data={"csrf": csrf, "name": "TEST nobody's"})
    assert r.status_code == 403 and "Вашого запису там немає" in r.text
    assert admin.execute(count).fetchone()[0] == before


def test_another_administrators_cycle_is_like_one_that_does_not_exist(conns):  # noqa: F811
    admin, web, _ = conns
    people(admin)
    theirs = repo_cycles.create_draft(web, SECRET, BEA)
    decided(admin, theirs)
    admin.execute("UPDATE cycle SET status = 'launched', launched_at = now() WHERE id = %s", (theirs,))
    mine = repo_cycles.create_draft(web, "TEST of Ann", ADA)
    sid = repo_pulse.create_series(web, "Series", "enps", BEA)
    wave = str(repo_pulse.draft_wave(web, sid, "TEST wave of Bea", date(2099, 1, 5), actor=BEA))
    repo = FakeRepo()
    repo.people |= {BEA}
    repo.scopes = {ADA: {"surveys_admin", "surveys_pulse"}}
    walked = 0
    for app in apps(web, repo):
        if app.state.run_mode == "test":
            continue  # its own sign-in; it adds no route that takes a cycle
        client = signed_in(app)
        csrf = re.search(r'name="csrf" value="([^"]+)"', client.get("/app/admin/cycles").text).group(1)

        def call(method, path, cid, data=None):
            url = path.replace("{cycle_id}", str(cid)).replace("{series_id}", str(cid))
            if method == "GET":
                return client.get(url)
            return client.post(url, data={"csrf": csrf, "cycle": str(cid), "confirm_name": SECRET, **(data or {})})

        for route in app.routes:
            rule = cycle_access.ROUTES.get(getattr(route, "path", None))
            if not isinstance(rule, frozenset) or "{cycle_id}" not in route.path:
                continue
            for method in route.methods & {"GET", "POST"}:
                hidden, unknown = call(method, route.path, theirs), call(method, route.path, uuid.uuid4())
                assert (hidden.status_code, hidden.text) == (unknown.status_code, unknown.text), (method, route.path)
                assert hidden.status_code == 404 and SECRET not in hidden.text, (method, route.path, hidden.status_code)
                walked += 1
        # a cycle named in the query or a form
        for method, path in (("GET", "/app/admin/templates?cycle={cycle_id}"), ("POST", "/app/admin/templates"),
                             ("GET", "/app/results?cycle={cycle_id}"), ("POST", "/app/nominate/open"),
                             ("GET", "/app/nominate?cycle={cycle_id}"), ("POST", "/app/nominate/add")):
            hidden, unknown = call(method, path, theirs), call(method, path, uuid.uuid4())
            assert hidden.status_code == unknown.status_code == 404 and SECRET not in hidden.text, (method, path)
        assert client.get(f"/app/admin/cycles/{mine}/questions/from?source={theirs}").status_code == 404
        # a pulse series is shared: its page lists the reader's waves only, and deleting it needs all of them
        series = client.get(f"/app/pulse/series/{sid}")
        assert series.status_code == 200 and wave not in series.text and "TEST wave of Bea" not in series.text
        assert client.get(f"/app/admin/manage/series/{sid}").status_code == 404
        assert call("POST", "/app/admin/manage/series/{series_id}/delete", sid).status_code == 404
        # lists
        for url in ("/app/admin/cycles", "/app/admin/progress", f"/app/admin/progress/{mine}", "/app/results", "/app/unlock",
                    "/app/reports", "/app/nominate", "/app/system", f"/app/admin/cycles/{mine}",
                    f"/app/admin/cycles/{mine}/questions/from"):
            page = client.get(url, follow_redirects=True)
            assert SECRET not in page.text and str(theirs) not in page.text, (url, page.status_code)
        assert client.get(f"/app/admin/cycles/{mine}/administrators").status_code == 200
    assert walked > 50
    assert admin.execute("SELECT name, status FROM cycle WHERE id = %s", (theirs,)).fetchone() == (SECRET, "launched")

    revoke(admin, BEA)  # nobody has it now: one line with the name, and it can be taken over
    hana = FakeMsal()
    hana.email, repo.people = HANA, repo.people | {HANA}
    repo.scopes[HANA] = {"surveys_hr"}
    support = signed_in(list(apps(web, repo, hana))[2])  # HR names an administrator for a cycle nobody has
    there = support.get(f"/app/admin/cycles/{theirs}/administrators")
    assert there.status_code == 200 and 'id="admins-add"' in there.text and 'id="admins-take"' not in there.text
    assert support.get(f"/app/admin/cycles/{mine}/administrators").status_code == 404
    assert f"/app/admin/cycles/{theirs}/administrators" in support.get("/app/admin/progress", follow_redirects=True).text

    client = signed_in(list(apps(web, repo))[2])
    listed = client.get("/app/admin/cycles").text
    assert SECRET in listed and f"/app/admin/cycles/{theirs}/administrators" in listed
    page = client.get(f"/app/admin/cycles/{theirs}/administrators")
    assert page.status_code == 200 and "bea" not in page.text
    assert client.get(f"/app/admin/cycles/{theirs}").status_code == 404
    csrf = re.search(r'name="csrf" value="([^"]+)"', page.text).group(1)
    assert client.post(f"/app/admin/cycles/{theirs}/administrators/take", data={"csrf": csrf}).status_code == 303
    assert client.get(f"/app/admin/cycles/{theirs}").status_code == 200


def test_hr_who_administers_other_cycles_only_extends_the_deadline_of_this_one(conns):  # noqa: F811
    admin, web, _ = conns
    people(admin)
    grant(admin, ADA, "surveys_hr")
    theirs = repo_cycles.create_draft(web, SECRET, BEA)
    decided(admin, theirs)
    admin.execute("UPDATE cycle SET status = 'launched', launched_at = now(), closes_at = now() + interval '5 days' "
                  "WHERE id = %s", (theirs,))
    repo = FakeRepo()
    repo.scopes = {ADA: {"surveys_admin", "surveys_hr"}}
    client = signed_in(list(apps(web, repo))[1])  # development mode: a test cycle may be changed
    page = client.get(f"/app/admin/manage/{theirs}")
    assert page.status_code == 200 and f"/{theirs}/deadline" in page.text
    assert f"/{theirs}/rename" not in page.text and f"/{theirs}/cancel" not in page.text
    csrf = re.search(r'name="csrf" value="([^"]+)"', page.text).group(1)
    for tail in ("rename", "cancel", "delete", "delete-finished"):
        assert client.post(f"/app/admin/manage/{theirs}/{tail}", data={"csrf": csrf}).status_code == 404, tail
    later = client.post(f"/app/admin/manage/{theirs}/deadline", data={"csrf": csrf, "closes_at": "2099-01-01T12:00"},
                        follow_redirects=False)
    assert later.status_code == 303
    assert admin.execute("SELECT closes_at > now() + interval '30 days' FROM cycle WHERE id = %s", (theirs,)).fetchone()[0]

