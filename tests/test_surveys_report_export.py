"""Export of one published 360 report (screens/report_export.py): the CSV and the print view carry exactly what the
report page shows that viewer, under the page's own access check, and each export writes one audit row. The last test
needs a throwaway Postgres (VEILBACK_TEST_PG_DSN)."""
import contextlib
import csv
import html
import io
import os
import re
import uuid

import pytest
from fastapi.testclient import TestClient

from veilback.web import holders, repo_report
from veilback.web.screens import report_export, view_as
from veilback.web.web import create_app
from sealed import sealed
from test_surveys_cycle_setup import FakeRepo
from test_surveys_report import SETTINGS, SECRET, FakeReports
from test_surveys_web_shell import STATE, FakeMsal

SCOPES = {"ann@x.test": set(), "mgr@x.test": set(), "hr@x.test": {"surveys_hr"}, "adm@x.test": {"surveys_admin"},
          "exec@x.test": {"surveys_exec"}, "box@x.test": {"surveys_ninebox"}, "key@x.test": {"surveys_key_holder"},
          "eve@x.test": set()}
NO_RIGHT = ["adm@x.test", "exec@x.test", "box@x.test", "key@x.test", "eve@x.test"]
REF = uuid.UUID("00000000-0000-4000-8000-00000000a0d1")  # the report's audit_ref
COMMENTS = {"self": ["своє-самооцінка"], "manager": ["слово-керівника"], "peer": [SECRET]}


def signed_in(monkeypatch, email, released=True, level="full", view="summary", hr=False, calibrated=None, mutate=None):
    fake = FakeReports(released=released, view=view, hr=hr)
    if fake.row:
        fake.row["payload"]["questions"][0]["comments"] = COMMENTS
        fake.row["audit_ref"] = REF
        if level:
            fake.row["report_access_level"] = level
        if calibrated:
            fake.row.update(calibrated=calibrated, calibration_reason="причина-калібрування")
        if mutate:
            mutate(fake.row)
    fake.install(monkeypatch)
    audits = []
    monkeypatch.setattr(holders, "audit", lambda conn, cid, action, actor, detail=None:
                        audits.append((cid, action, actor, detail)))
    repo = FakeRepo()
    repo.scopes = SCOPES
    msal = FakeMsal()
    client = TestClient(create_app(SETTINGS, connect=contextlib.nullcontext, repo=repo, msal_app=msal),
                        base_url="https://surveys.test", follow_redirects=False)
    msal.email = email
    client.get("/app/login")
    client.get("/app/auth/callback", params={"state": STATE, "code": "c"})
    return client, f"/app/reports/{fake.cid}/ann@x.test", fake, audits


def read_csv(response):
    assert response.content.startswith(b"\xef\xbb\xbf")
    return list(csv.reader(io.StringIO(response.content.decode("utf-8-sig")), delimiter=";"))


def page_table(text):
    """The comparison table of the page as plain words per cell."""
    table = re.search(r'<div class="tablewrap"><table[^>]*>(.*?)</table>', text, re.S).group(1)
    rows = []
    for tr in re.findall(r"<tr[^>]*>(.*?)</tr>", table, re.S)[1:]:
        cells = [re.sub(r'<div class="small" id="calibrated">.*?</div>', "", td, flags=re.S)
                 for td in re.findall(r"<td[^>]*>(.*?)</td>", tr, re.S)]
        words = [" ".join(html.unescape(re.sub(r"<[^>]+>", " ", c)).split()) for c in cells]
        # the screen says it short (the long sentence is its title), the file has no hover: it keeps the sentence
        rows.append([report_export.TOO_FEW if w == "приховано" else w for w in words])
    return rows


def csv_table(rows):
    start = next(i for i, r in enumerate(rows) if r and r[0] == "Компетенція") + 1
    end = next(i for i, r in enumerate(rows) if r and r[0] == "Загалом") + 1
    return [[re.sub(r"\((?!потрібно)(.*?)\)$", r"\1", re.sub(r"^([+\u2212]?\d),(\d)", r"\1.\2", c)) for c in r] for r in rows[start:end]]


VIEWERS = [("ann@x.test", {}),
           *(("mgr@x.test", {"view": v, "level": "full"}) for v in ("summary", "full")),
           *(("hr@x.test", {"hr": h, "level": "full"}) for h in (False, True))]


@pytest.mark.parametrize("email,kw", VIEWERS)
def test_the_export_holds_exactly_what_the_page_shows_this_viewer(monkeypatch, email, kw):  # rule: R2, R3, A1
    client, url, fake, audits = signed_in(monkeypatch, email, calibrated=3.8, **kw)
    page = client.get(url)
    assert page.status_code == 200 and audits == []
    response = client.get(url + "/export.csv")
    rows = read_csv(response)
    cells = [c for r in rows for c in r]
    for group in COMMENTS.values():
        assert (group[0] in cells) == (group[0] in page.text)
    assert ("причина-калібрування" in cells) == ("причина-калібрування" in page.text) == (email == "hr@x.test")
    assert ["Узгоджена оцінка", "3,8"] in rows
    assert csv_table(rows) == page_table(page.text)
    assert audits == [(fake.cid, "report_export", email, f"report 360 csv; report {REF}")]
    assert response.headers["content-disposition"] == f'attachment; filename="report-360-{fake.cid}.csv"'


@pytest.mark.parametrize("email,kw", [
    *(("ann@x.test", {"level": lv}) for lv in (None, "view", "share", "everything")),
    *(("mgr@x.test", {"view": v, "level": lv}) for v in ("summary", "full") for lv in (None, "view", "share")),
    *(("hr@x.test", {"hr": h, "level": lv}) for h in (False, True) for lv in (None, "view", "share"))])
def test_below_full_nobody_exports_or_prints_the_person_included(monkeypatch, email, kw):
    client, url, _, audits = signed_in(monkeypatch, email, **kw)
    page = client.get(url)
    assert page.status_code == 200 and "noexport" in page.text and "id=\"no-export\"" in page.text
    assert "export.csv" not in page.text and "data-print" not in page.text
    for path in ("/export.csv", "/print"):
        response = client.get(url + path)
        assert response.status_code == 403 and SECRET not in response.text
    assert audits == []


def test_hidden_not_assigned_and_not_asked_cells_say_so_and_carry_no_number():  # rule: A1
    assert report_export.score({"shown": False}) == report_export.TOO_FEW
    assert report_export.score({"shown": False, "none": True}) == "немає"
    assert report_export.score({"shown": False, "asked": False, "none": True}) == "не питали"
    assert report_export.score({"shown": True, "text": "4.2", "band": None}) == "4,2"


@pytest.mark.parametrize("email", NO_RIGHT)
@pytest.mark.parametrize("released", [True, False])
def test_who_cannot_open_the_report_cannot_export_it(monkeypatch, email, released):  # rule: R1, R5
    client, url, _, audits = signed_in(monkeypatch, email, released=released)
    for path in ("", "/export.csv", "/print"):
        response = client.get(url + path)
        assert response.status_code == 403 and SECRET not in response.text
    assert audits == []


def test_an_unpublished_report_is_not_exported_and_signing_in_is_required(monkeypatch):
    for who in ("ann@x.test", "mgr@x.test", "hr@x.test"):
        client, url, _, audits = signed_in(monkeypatch, who, released=False)
        assert [client.get(url + p).status_code for p in ("/export.csv", "/print")] == [404, 404]
        assert audits == []
    client, url, _, audits = signed_in(monkeypatch, "ann@x.test")
    client.cookies.clear()
    assert client.get(url + "/export.csv").status_code == 401 and audits == []


@pytest.mark.parametrize("start", ["=", "+", "-", "@", "\t", "\r", "\n", "＝"])
def test_text_a_spreadsheet_would_run_is_neutralised(monkeypatch, start):
    bad = start + 'cmd|"/c calc";A1'

    def mutate(row):
        row["payload"]["questions"][0]["comments"] = {"peer": [bad]}
        row["reviewee_name"] = row["cycle_name"] = bad

    client, url, _, _ = signed_in(monkeypatch, "ann@x.test", mutate=mutate)
    response = client.get(url + "/export.csv")
    cells = [c for r in read_csv(response) for c in r]
    assert cells.count("'" + bad) == 3 and bad not in cells
    assert "calc" not in response.headers["content-disposition"]


def test_the_print_view_is_the_page_with_every_section_open(monkeypatch):
    client, url, fake, audits = signed_in(monkeypatch, "mgr@x.test", view="full", level="full")
    response = client.get(url + "/print")
    assert response.status_code == 200 and SECRET in response.text
    assert not re.search(r"<details\b(?![^>]*\sopen\b)", response.text)
    assert report_export.PRINT_CSS in response.text and " style=" not in response.text  # the CSP forbids inline style
    assert client.get("/app/static/css/report_print.css").status_code == 200
    assert audits == [(fake.cid, "report_export", "mgr@x.test", f"report 360 print; report {REF}")]


def test_under_view_as_the_audit_row_names_the_real_person_and_the_viewed_one(monkeypatch):  # rule: W7
    monkeypatch.setattr(view_as, "restrict_to_test_cycles", lambda conn: None)
    seen = []
    monkeypatch.setattr(holders, "audit", lambda conn, cid, action, actor, detail=None: seen.append((actor, detail)))

    class Request:
        session = {"view_as": "ann@x.test", "email": "adm@x.test"}
        state = type("State", (), {})()

    app = type("App", (), {"routes": [], "get": lambda self, path: (lambda f: self.routes.append(f) or f)})()
    app.routes.append(type("R", (), {"path": report_export.PAGE_PATH, "methods": {"GET"}, "endpoint": staticmethod(
        lambda **kw: type("P", (), {"body": b"<head></head>", "context": {"own": True, "report": {"audit_ref": REF, "report_access_level": "full", "released_at": 1}}})())})())
    report_export.register(app, None, None)
    app.routes[-1](cycle_id=uuid.uuid4(), reviewee="ann@x.test", request=Request(), email="ann@x.test", conn=None)
    assert seen == [("adm@x.test", f"report 360 print; report {REF}; view-as ann@x.test")]


PG = os.environ.get("VEILBACK_TEST_PG_DSN")


@pytest.mark.skipif(not PG, reason="VEILBACK_TEST_PG_DSN not set")
def test_db_the_web_role_may_write_the_export_audit_row_for_a_360_cycle(monkeypatch):
    import psycopg
    from psycopg.conninfo import make_conninfo
    from psycopg.rows import dict_row

    from veilback.jobs import apply_migrations

    name = "vb_report_export_" + uuid.uuid4().hex[:8]
    with psycopg.connect(PG, autocommit=True) as admin:
        admin.execute(f'CREATE DATABASE "{name}"')
    try:
        dsn = make_conninfo(PG, dbname=name)
        monkeypatch.setenv("SURVEYS_OWNER_DATABASE_URL", dsn)
        monkeypatch.setenv("SURVEYS_EXPECTED_DB", name)
        monkeypatch.delenv("SURVEYS_OWNER_ROLE", raising=False)
        monkeypatch.setattr("sys.argv", ["apply_migrations"])
        assert apply_migrations.main() == 0
        with psycopg.connect(dsn, autocommit=True, row_factory=dict_row) as db:
            cid = db.execute("INSERT INTO cycle (name, status) VALUES ('TEST x', 'released') RETURNING id").fetchone()["id"]
            for who in ("ann@x.test", "bob@x.test"):
                db.execute("INSERT INTO report (cycle_id, reviewee, payload, released_at) VALUES (%s, %s, %s, now())",
                           (cid, who, sealed(db, cid, who, {})))
            db.execute("SET ROLE surveys_web")
            ref = repo_report.get_report(db, cid, "ann@x.test")["audit_ref"]
            holders.audit(db, cid, report_export.AUDIT_ACTION, "hr@x.test", f"report 360 csv; report {ref}")
            with pytest.raises(psycopg.errors.InsufficientPrivilege):  # the reference cannot be moved to another report
                db.execute("UPDATE report SET audit_ref = gen_random_uuid() WHERE cycle_id = %s", (cid,))
            db.execute("RESET ROLE")
            assert db.execute("SELECT actor, detail FROM cycle_audit WHERE cycle_id = %s", (cid,)).fetchall() == [
                {"actor": "hr@x.test", "detail": f"report 360 csv; report {ref}"}]
            # the row leads to exactly the exported report, and holds neither the name nor the address
            assert db.execute("SELECT r.reviewee FROM cycle_audit a JOIN report r ON a.detail LIKE '%%' || r.audit_ref "
                              "|| '%%' WHERE a.cycle_id = %s", (cid,)).fetchall() == [{"reviewee": "ann@x.test"}]
            for role in ("surveys_notify", "surveys_retention"):  # no new reader of the reference
                assert not db.execute("SELECT has_column_privilege(%s, 'report', 'audit_ref', 'SELECT') AS y",
                                      (role,)).fetchone()["y"]
    finally:
        with psycopg.connect(PG, autocommit=True) as admin:
            admin.execute(f'DROP DATABASE "{name}" WITH (FORCE)')


@pytest.mark.parametrize("text,out", [
    ("a;=1+1", "a;'=1+1"), ("a, =1", "a, '=1"), ("a\n+1", "a\n'+1"), ("a\t@x", "a\t'@x"), ("a;\uff1d1", "a;'\uff1d1"),
    ("=1;=2", "'=1;'=2"), ("a-b = c; d", "a-b = c; d"), (None, "")])
def test_a_formula_after_a_separator_inside_a_text_is_neutralised(text, out):
    assert report_export.safe(text) == out


@pytest.mark.skipif(not PG, reason="VEILBACK_TEST_PG_DSN not set")
def test_db_the_team_rows_are_the_others_of_the_department_of_a_released_cycle(monkeypatch):
    import psycopg
    from psycopg.conninfo import make_conninfo
    from psycopg.rows import dict_row

    from veilback.jobs import apply_migrations

    name = "vb_report_team_" + uuid.uuid4().hex[:8]
    with psycopg.connect(PG, autocommit=True) as admin:
        admin.execute(f'CREATE DATABASE "{name}"')
    try:
        dsn = make_conninfo(PG, dbname=name)
        monkeypatch.setenv("SURVEYS_OWNER_DATABASE_URL", dsn)
        monkeypatch.setenv("SURVEYS_EXPECTED_DB", name)
        monkeypatch.delenv("SURVEYS_OWNER_ROLE", raising=False)
        monkeypatch.setattr("sys.argv", ["apply_migrations"])
        assert apply_migrations.main() == 0
        with psycopg.connect(dsn, autocommit=True, row_factory=dict_row) as db:
            cid = db.execute("INSERT INTO cycle (name, status) VALUES ('TEST t', 'launched') RETURNING id").fetchone()["id"]
            for who, dep in (("ann", "A"), ("bob", "A"), ("cat", "A"), ("dan", "B"), ("mgr", None)):
                db.execute("INSERT INTO directory (person_key, work_email, display_name, department) VALUES (%s, %s, %s, %s)",
                           (who, who + "@x.test", who, dep))
                if dep:
                    db.execute("INSERT INTO report (cycle_id, reviewee, payload, released_at) VALUES (%s, %s, %s, now())",
                               (cid, who + "@x.test", sealed(db, cid, who + "@x.test", {"who": who})))
            db.execute("UPDATE cycle SET status = 'closed' WHERE id = %s", (cid,))
            db.execute("INSERT INTO published_counts (cycle_id, received, destroyed) VALUES (%s, 1, 1)", (cid,))
            db.execute("UPDATE cycle SET status = 'released' WHERE id = %s", (cid,))  # freezes the departments
            db.execute("SET ROLE surveys_web")
            rows = repo_report.team_reports(db, cid, "ANN@x.test", "ann@x.test", False)
            assert sorted((r["payload"]["who"], r["known"]) for r in rows) == [("bob", False), ("cat", False)]
            assert [r["known"] for r in repo_report.team_reports(db, cid, "ann@x.test", "mgr@x.test", True)] == [True, True]
            assert repo_report.team_reports(db, cid, "dan@x.test", "dan@x.test", False) == []
    finally:
        with psycopg.connect(PG, autocommit=True) as admin:
            admin.execute(f'DROP DATABASE "{name}" WITH (FORCE)')


def test_no_number_of_people_in_the_page_the_print_view_or_the_file(monkeypatch):
    client, url, _, _ = signed_in(monkeypatch, "ann@x.test")
    for text in (client.get(url).text, client.get(url + "/print").text,
                 client.get(url + "/export.csv").content.decode("utf-8-sig")):
        assert not re.search(r"\bn=", text) and "Колеги" in text
