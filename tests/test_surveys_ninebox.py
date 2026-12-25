"""9-box (lane N). Screen rules run on the fake client (queries patched at the repo boundary, as test_surveys_heatmap);
the SQL, the audit, the guard and the retention cascade only run against a real scratch Postgres: set
VEILBACK_TEST_PG_ADMIN_URL (those tests are skipped without it)."""
import datetime as dt
import os
import uuid

import psycopg
import pytest
from psycopg.rows import dict_row

from veilback.core import protocol
from veilback.jobs import apply_migrations, retention_purge as rp
from veilback.web import repo_heatmap
from veilback.web.screens import results
from veilback.web.screens import heatmap
from sealed import sealed
from test_surveys_web_shell import client, repo, msal, sign_in, csrf_of  # noqa: F401  (fixtures)
from test_surveys_heatmap import Q, get

CYC = uuid.uuid4()


def person(name, potential, calibrated):
    return {"person_key": "k-" + name, "reviewee": name, "name": name, "department": "X", "calibrated": calibrated, "payload": {}, "potential": potential}


# high row: 3 high-potential people (a cell at k) and 1 low-potential; 1 low/low (under k); 1 without potential (not in the grid)
ROWS = [person("Анна", "high", 4.5), person("Борис", "high", 4.2), person("Віра", "high", 4.0),
        person("Єва", "low", 4.1), person("Гліб", "low", 3.0), person("Дана", None, 4.5)]


@pytest.fixture(autouse=True)
def no_switcher(monkeypatch, request):
    if "web" not in request.fixturenames:  # a database test reads the real list
        monkeypatch.setattr(repo_heatmap, "released_cycles", lambda conn: [])


@pytest.fixture
def real_cycle(monkeypatch):
    monkeypatch.setattr(repo_heatmap, "latest_cycle", lambda conn, cycle=None: {"id": CYC, "name": "TEST H2"})
    monkeypatch.setattr(repo_heatmap, "load", lambda conn, cid, *_: (Q, ROWS))
    monkeypatch.setattr(repo_heatmap, "load_nine", lambda conn, cid: ROWS)


def test_hr_sees_names_exec_sees_counts_and_a_thin_cell_is_blank(client, msal, repo, real_cycle):
    hr = get(client, msal, repo, {"surveys_hr"}, "/app/heatmap?tab=nb").text
    assert "Анна" in hr and "Гліб" in hr and "Дана" in hr and "/app/heatmap/potential" in hr  # names, setter form
    ex = get(client, msal, repo, {"surveys_exec"}, "/app/heatmap?tab=nb").text
    assert "3 особи" in ex and "<b>Потенційні зірки</b>3" not in ex  # the full cell: a count
    assert "Анна" not in ex and "Гліб" not in ex and "/app/heatmap/potential" not in ex  # no names, no form
    assert ex.count("замало даних") >= 8  # the 8 other cells are under k (incl. Гліб's single person)


def people(grid):
    """One person per count of a result x potential grid, everyone with a potential (the worst case for subtraction)."""
    value = {"high": 4.5, "mid": 3.7, "low": 2.0}
    return [person(f"{r}{c}{i}", pot, value[res]) for r, res in enumerate(heatmap.NINE_RESULT)
            for c, pot in enumerate(heatmap.NINE_POTENTIAL) for i in range(grid[3 * r + c])]


def exec_view(grid, k):
    rows = people(grid)
    perf = heatmap.performance(rows, k)
    cells = tuple(c["n"] for row in heatmap.ninebox(rows, False, perf, k) for c in row)
    return cells, tuple(b["n"] for b in perf) if perf else None


def test_exec_cannot_subtract_a_lone_small_cell_from_its_row():
    # the audit's case: high row [1, 4, 5] with the band total 10 next to it
    (cells, bands) = exec_view((1, 4, 5, 0, 0, 0, 0, 0, 0), 3)
    assert cells[0] is None and cells[1] is None  # the small one and the smallest shown one
    assert exec_view((3, 0, 0, 3, 4, 5, 4, 4, 4), 3)[0][:3] == (None,) * 3  # 3 of a band of 3: the zeros would follow
    # a hidden band hides its whole row: a shown 4 would say the band is at least 4
    cells, bands = exec_view((5, 5, 5, 4, 1, 0, 1, 0, 0), 3)
    assert bands == (15, None, None) and cells == (5, 5, 5) + (None,) * 6
    # HR is not limited
    assert [c["n"] for row in heatmap.ninebox(people((1, 4, 5, 0, 0, 0, 0, 0, 0)), True) for c in row][:3] == [1, 4, 5]


def grids(total, cells=9):
    if cells == 1:
        yield (total,)
        return
    for n in range(total + 1):
        for rest in grids(total - n, cells - 1):
            yield (n, *rest)


@pytest.mark.parametrize("k,total", [(2, 5), (2, 7), (3, 7), (3, 9)])
def test_no_hidden_cell_or_band_follows_from_everything_the_exec_sees(k, total):
    """Exhaustive: every way to put `total` people into the 9 cells, grouped by what the exec sees (shown cells, shown bands,
    and the grand total). In each group a hidden cell and a hidden band must have at least two possible values, so nobody can
    work one out, not even by knowing the suppression rule."""
    seen = {}
    for g in grids(total):
        full = g + (sum(g[:3]), sum(g[3:6]), sum(g[6:]))
        cells, bands = exec_view(g, k)
        shown = cells + (bands or (None,) * 3)
        assert all(s in (None, n) for s, n in zip(shown, full))
        values = seen.setdefault(shown, [set() for _ in full])
        for i, n in enumerate(full):
            values[i].add(n)
    for shown, values in seen.items():
        for s, v in zip(shown, values):
            assert s is not None or len(v) > 1, (shown, values)


def test_manager_and_employee_get_403_on_page_and_on_set(client, msal, repo, real_cycle, monkeypatch):
    calls = []
    monkeypatch.setattr(repo_heatmap, "set_potential", lambda *a: calls.append(a))
    assert get(client, msal, repo, set(), "/app/heatmap?tab=nb").status_code == 403
    for scopes in (set(), {"surveys_exec"}, {"surveys_admin"}):
        repo.scopes["ann@x.test"] = scopes
        body = {"cycle": str(CYC), "person": "k-Анна", "potential": "low", "csrf": csrf_of(client)}
        assert client.post("/app/heatmap/potential", data=body).status_code == 403
    assert calls == []


def test_hr_set_goes_through_the_repo_and_bad_input_or_unreleased_cycle_is_refused(client, msal, repo, real_cycle, monkeypatch):
    calls = []
    monkeypatch.setattr(repo_heatmap, "set_potential", lambda conn, c, p, pot, actor: calls.append((p, pot, actor)))
    get(client, msal, repo, {"surveys_hr"})
    body = {"cycle": str(CYC), "person": "k-Анна", "potential": "mid", "csrf": csrf_of(client)}
    assert client.post("/app/heatmap/potential", data=body).status_code == 303
    assert client.post("/app/heatmap/potential", data={**body, "potential": ""}).status_code == 303  # clear
    assert client.post("/app/heatmap/potential", data={**body, "potential": "top"}).status_code == 400
    assert calls == [("k-Анна", "mid", "ann@x.test"), ("k-Анна", None, "ann@x.test")]

    def refuse(*a):
        raise repo_heatmap.NotReleased()
    monkeypatch.setattr(repo_heatmap, "set_potential", refuse)
    assert client.post("/app/heatmap/potential", data=body).status_code == 409


# ---- real Postgres -------------------------------------------------------------------------------------------------
ADMIN_URL = os.environ.get("VEILBACK_TEST_PG_ADMIN_URL")
db = pytest.mark.skipif(not ADMIN_URL, reason="VEILBACK_TEST_PG_ADMIN_URL not set (needs a scratch Postgres)")
NOW = dt.datetime(2030, 6, 1, 12, 0, tzinfo=dt.timezone.utc)


@pytest.fixture(scope="module")
def dbname():
    name = "ninebox_" + uuid.uuid4().hex[:10]
    with psycopg.connect(ADMIN_URL, autocommit=True) as c:
        c.execute(f'CREATE DATABASE "{name}"')
    try:
        yield name
    finally:
        with psycopg.connect(ADMIN_URL, autocommit=True) as c:
            c.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')


@pytest.fixture(scope="module")
def admin(dbname):
    with psycopg.connect(psycopg.conninfo.make_conninfo(ADMIN_URL, dbname=dbname), autocommit=True, row_factory=dict_row) as conn:
        conn.execute("CREATE TABLE IF NOT EXISTS schema_migrations (filename text PRIMARY KEY, applied_at timestamptz NOT NULL DEFAULT now())")
        for f in sorted((f for f in apply_migrations.MIGRATIONS.iterdir() if f.name.endswith(".sql")), key=lambda f: f.name):
            with conn.transaction():
                conn.execute("SELECT set_config('surveys.protocol_namespace', %s, true)", (protocol.namespace(),))
                conn.execute(f.read_text(encoding="utf-8"))
                conn.execute("INSERT INTO schema_migrations (filename) VALUES (%s)", (f.name,))
        yield conn


@pytest.fixture
def web(dbname, admin):
    with psycopg.connect(psycopg.conninfo.make_conninfo(ADMIN_URL, dbname=dbname), autocommit=True, row_factory=dict_row) as conn:
        conn.execute("SET ROLE surveys_web")
        yield conn


@pytest.fixture(autouse=True)
def _clean(request):
    yield
    if "admin" in request.fixturenames:
        admin = request.getfixturevalue("admin")
        admin.execute("SET session_replication_role = replica")
        for t in ("report_potential", "report_version", "report", "cycle_audit", "cycle"):
            admin.execute(f"DELETE FROM {t}")
        admin.execute("RESET session_replication_role")


def seed(admin, status="released", released=True, left=False, released_at=NOW):
    cid = uuid.uuid4()
    admin.execute("INSERT INTO cycle (id, name, status) VALUES (%s, 'c', %s)", (cid, status))
    admin.execute("INSERT INTO report (cycle_id, reviewee, reviewee_person, payload, released_at, reviewee_left) "
                  "VALUES (%s, 'p@example.test', 'pk1', %s, %s, %s)",
                  (cid, sealed(admin, cid, "p@example.test", {}), released_at if released else None, left))
    return cid


def test_the_page_offers_every_released_cycle_and_the_tabs_keep_the_chosen_one(client, msal, repo, real_cycle, monkeypatch):
    other = uuid.uuid4()
    monkeypatch.setattr(repo_heatmap, "released_cycles", lambda conn: [{"id": CYC, "name": "TEST H2"}, {"id": other, "name": "TEST H1"}])
    text = get(client, msal, repo, {"surveys_hr"}, f"/app/heatmap?tab=nb&cycle={CYC}").text
    assert f'href="/app/heatmap?tab=nb&amp;cycle={other}">TEST H1' in text  # the switcher stays on the same tab
    assert f'cycle={CYC}" aria-current="true">TEST H2' in text
    assert f'href="/app/heatmap?tab=hm&amp;cycle={CYC}"' in text  # changing the tab does not change the cycle
    monkeypatch.setattr(repo_heatmap, "released_cycles", lambda conn: [{"id": CYC, "name": "TEST H2"}])
    assert 'aria-label="Цикл"' not in get(client, msal, repo, {"surveys_hr"}, "/app/heatmap").text  # one cycle: nothing to choose


@db
def test_the_switcher_lists_exactly_the_cycles_the_page_can_show(admin, web):
    shown = {seed(admin), seed(admin)}
    seed(admin, status="closed", released=False)
    seed(admin, status="released", released=False)
    listed = [r["id"] for r in repo_heatmap.released_cycles(web)]
    assert set(listed) == shown and listed[0] == repo_heatmap.latest_cycle(web)["id"]


@db
def test_results_switcher_lists_exactly_the_cycles_the_results_page_can_show(admin, web):
    shown = {seed(admin), seed(admin, status="closed", released=False)}
    admin.execute("INSERT INTO cycle (id, name, status) VALUES (%s, 'no reports', 'closed')", (uuid.uuid4(),))
    seed(admin, status="draft")
    listed = [r["id"] for r in results.result_cycles(web)]
    assert set(listed) == shown and listed[0] == results.latest_cycle(web)["id"]


@db
def test_set_change_clear_is_audited_without_naming_anyone(admin, web):
    cid = seed(admin)
    assert repo_heatmap.set_potential(web, cid, "pk1", "low", "hr@example.test") is True
    assert repo_heatmap.set_potential(web, cid, "pk1", "low", "hr@example.test") is False  # no change, no audit row
    assert repo_heatmap.set_potential(web, cid, "pk1", "high", "hr@example.test") is True
    assert repo_heatmap.set_potential(web, cid, "pk1", None, "hr@example.test") is True
    rows = admin.execute("SELECT actor, detail FROM cycle_audit WHERE action = 'potential' ORDER BY id").fetchall()
    assert [r["detail"] for r in rows] == ["потенціал змінено"] * 3  # 0095: no value in the plain-text audit
    assert {r["actor"] for r in rows} == {"hr@example.test"}
    assert not any("pk1" in r["detail"] or "example.test" in r["detail"] for r in rows)
    assert admin.execute("SELECT count(*) AS n FROM report_potential").fetchone()["n"] == 0


@db
@pytest.mark.parametrize("kwargs", [dict(status="closed"), dict(released=False), dict(left=True)],
                         ids=["cycle-not-released", "report-not-released", "reviewee-left"])
def test_only_a_fully_released_cycle_and_a_released_report(admin, web, kwargs):
    cid = seed(admin, **kwargs)
    with pytest.raises(repo_heatmap.NotReleased):
        repo_heatmap.set_potential(web, cid, "pk1", "mid", "hr@example.test")
    assert admin.execute("SELECT count(*) AS n FROM report_potential").fetchone()["n"] == 0
    assert admin.execute("SELECT count(*) AS n FROM cycle_audit WHERE action = 'potential'").fetchone()["n"] == 0


@db
def test_unknown_person_is_refused_and_load_nine_returns_the_set_potential(admin, web):
    cid = seed(admin)
    with pytest.raises(repo_heatmap.NotReleased):
        repo_heatmap.set_potential(web, cid, "nobody", "mid", "hr@example.test")
    repo_heatmap.set_potential(web, cid, "pk1", "mid", "hr@example.test")
    [row] = repo_heatmap.load_nine(web, cid)
    assert row["person_key"] == "pk1" and row["potential"] == "mid"


@db
def test_retention_purge_of_the_report_removes_the_potential(admin, dbname):
    cid = seed(admin, released_at=NOW - dt.timedelta(days=rp.DEFAULT_DAYS["reports"]) - dt.timedelta(hours=1))
    admin.execute("INSERT INTO report_potential (cycle_id, person_key, potential) VALUES (%s, 'pk1', %s)", (cid, sealed(admin, cid, "pk1", "mid", "potential")))
    with psycopg.connect(psycopg.conninfo.make_conninfo(ADMIN_URL, dbname=dbname), autocommit=True) as job:
        job.execute("SET ROLE surveys_retention")
        rp.run(job, dict(rp.DEFAULT_DAYS), now=NOW)
    assert admin.execute("SELECT count(*) AS n FROM report").fetchone()["n"] == 0
    assert admin.execute("SELECT count(*) AS n FROM report_potential").fetchone()["n"] == 0
