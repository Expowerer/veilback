"""Progress screen: scope gate, participation maths, no answer content. Rows come from a fake of repo_progress."""
import contextlib
import re
import uuid

import pytest
from fastapi.testclient import TestClient

from veilback.web.screens import progress
from veilback.web.web import create_app
from test_surveys_cycle_setup import SETTINGS, FakeCycles, FakeRepo
from test_surveys_web_shell import STATE, FakeMsal

CID = uuid.uuid4()
CYCLE = {"id": CID, "name": "Річне ревʼю", "status": "launched", "launched_at": None, "closes_at": None}
ROWS = [
    {"email": "a@x.test", "name": "Оксана Мельник", "department": "QA", "assigned": 9, "done": 9, "issued": 9},
    {"email": "b@x.test", "name": "Ірина Бондар", "department": "QA", "assigned": 9, "done": 8, "issued": 9},
    {"email": "c@x.test", "name": "Олена Ткачук", "department": None, "assigned": 6, "done": 0, "issued": 0},
]


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setattr(progress.repo_progress, "list_cycles", lambda conn: [CYCLE])
    monkeypatch.setattr(progress.repo_progress, "get_cycle", lambda conn, cid: CYCLE if cid == CID else None)
    monkeypatch.setattr(progress.repo_progress, "reviewer_rows", lambda conn, cid: ROWS)
    monkeypatch.setattr(progress.repo_progress, "answers_warning", lambda conn, cid: None)  # SQL: test_surveys_answers_warning
    msal = FakeMsal()
    app_repo = FakeRepo()
    app = create_app(SETTINGS, connect=contextlib.nullcontext, repo=app_repo, msal_app=msal, cycles_repo=FakeCycles())
    c = TestClient(app, base_url="https://surveys.test", follow_redirects=False)
    c.msal = msal
    c.repo = app_repo
    return c


def sign_in(c, email):
    c.msal.email = email
    c.get("/app/login")
    c.get("/app/auth/callback", params={"state": STATE, "code": "c"})


def test_N8_launched_cycle_shows_bands_only_exact_after_close(client, monkeypatch):  # rule: N8, Q9
    sign_in(client, "ann@x.test")
    html = client.get(f"/app/admin/progress/{CID}").text  # CYCLE is launched
    for gone in ("71%", "89%", "9/9", "8/9", "0/6", "Бюлетенів видано"):
        assert gone not in html
    assert "50-99%" in html and "1-4" in html  # overall band + coarse not-started count only
    for gone in ("Завершив", "В процесі", "Статус", 'class="bar', "chip ok", "chip warn", "chip bad"):  # Q9
        assert gone not in html
    assert "Оксана Мельник" in html  # the roster itself stays
    d = progress.build(ROWS)
    assert all(p[k] is None for p in d["people"] for k in ("label", "wcls", "chip", "status"))
    assert d["overall_label"] == "50-99%" and d["issued"] is None and d["not_started"] == "1-4"
    assert all(p["issued"] is None and p["assigned"] is None and p["pct"] is None for p in d["people"])
    closed = dict(CYCLE, status="closed")
    monkeypatch.setattr(progress.repo_progress, "get_cycle", lambda conn, cid: closed)
    html = client.get(f"/app/admin/progress/{CID}").text
    assert "71%" in html and "9/9" in html and "Розпочато форм" in html


def test_N8_199_of_200_is_not_rounded_into_100():  # rule: N8
    rows = [{"email": "a", "name": "A B", "department": "X", "assigned": 200, "done": 199, "issued": 200}]
    d = progress.build(rows)
    assert d["overall_label"] == "50-99%" and d["people"][0]["label"] is None and not d["people"][0]["full"]


def test_progress_percent_is_half_up_and_never_100_before_everyone_is_done():  # rule: A4, Q3
    assert progress.percent(1, 8) == 13 and progress.percent(3, 8) == 38  # half-even gave 12 for 1 of 8
    assert progress.percent(199, 200) == 99 and progress.percent(1999, 2000) == 99  # 99.95 would round to 100
    assert progress.percent(8, 8) == 100 and progress.percent(0, 0) == 0
    rows = [{"email": "a", "name": "A B", "department": "X", "assigned": 2000, "done": 1999, "issued": 2000}]
    d = progress.build(rows, exact=True)
    assert d["overall_label"] == "99%" and d["people"][0]["label"] == "99%" and not d["people"][0]["full"]


def test_Q3_Q4_build_participation_and_status():  # rule: Q3, Q4, L4
    d = progress.build(ROWS, exact=True)
    assert (d["overall"], d["count"], d["issued"], d["not_started"]) == (71, 3, 18, 1)  # 17 of 24 done
    assert [p["status"] for p in d["people"]] == ["Завершив", "Закрито, частково", "Закрито без відповіді"]  # L4: exact = ended
    assert d["people"][1]["wcls"] == "w90" and d["people"][2]["team"] == "-"
    assert progress.build([], exact=True)["overall"] == 0


def test_Q7_admin_sees_the_screen_with_the_mock_blocks(client, monkeypatch):  # rule: Q2, Q7
    monkeypatch.setattr(progress.repo_progress, "get_cycle", lambda conn, cid: dict(CYCLE, status="closed"))
    sign_in(client, "ann@x.test")
    assert client.get("/app/admin/progress").headers["location"] == f"/app/admin/progress/{CID}"
    html = client.get(f"/app/admin/progress/{CID}").text
    for text in ("Прогрес: Річне ревʼю", "Загальна участь", "71%", "Оксана Мельник", "9/9", "Закрито без відповіді"):
        assert text in html
    # Q7/K9: «Нагадати» is a record-only form on a launched cycle, else a disabled button that says why
    assert re.search(r'action="/app/admin/progress/[^"]+/remind"', html) or re.search(
        r"<button[^>]*disabled[^>]*title=\"Нагадувати можна лише в запущеному циклі\"", html)
    assert "style=" not in html


def test_Q1_hr_and_admin_open_others_refused(client):  # rule: Q1
    assert client.get(f"/app/admin/progress/{CID}").status_code == 401
    sign_in(client, "bob@x.test")  # surveys_hr only
    assert client.get(f"/app/admin/progress/{CID}").status_code == 200
    client.repo.scopes["eve@x.test"] = {"surveys_exec"}  # signed in, no progress scope
    sign_in(client, "eve@x.test")
    assert client.get("/app/admin/progress").status_code == 403
    assert client.get(f"/app/admin/progress/{CID}").status_code == 403


def test_Q5_unknown_and_draft_cycle_are_404(client, monkeypatch):  # rule: Q5
    sign_in(client, "ann@x.test")
    assert client.get(f"/app/admin/progress/{uuid.uuid4()}").status_code == 404
    draft = dict(CYCLE, status="draft")
    monkeypatch.setattr(progress.repo_progress, "get_cycle", lambda conn, cid: draft)
    assert client.get(f"/app/admin/progress/{CID}").status_code == 404


def test_Q5_no_started_cycle_renders_empty_page(client, monkeypatch):  # rule: Q5
    monkeypatch.setattr(progress.repo_progress, "list_cycles", lambda conn: [])
    sign_in(client, "ann@x.test")
    assert "прогресу немає" in client.get("/app/admin/progress").text


def test_Q3_bar_is_full_only_at_100():  # rule: Q3
    rows = [{"email": "a", "name": "A B", "department": "X", "assigned": 100, "done": 99, "issued": 100},
            {"email": "b", "name": "C D", "department": "X", "assigned": 4, "done": 4, "issued": 4}]
    assert [p["wcls"] for p in progress.build(rows, exact=True)["people"]] == ["w95", "w100"]


def test_Q2_repo_reads_no_answer_tables():  # rule: Q2
    import inspect
    from veilback.web import repo_progress
    src = inspect.getsource(repo_progress).lower()
    for table in ("submission", "spent_token", "ballot", "report"):
        assert f"from {table}" not in src and f"join {table}" not in src


def test_Q6_row_cap_keeps_the_true_count(monkeypatch):  # rule: Q6
    rows = [{"email": str(i), "name": f"P {i}", "department": None, "assigned": 1, "done": 0, "issued": 0}
            for i in range(progress.MAX_ROWS + 5)]
    d = progress.build(rows)
    assert (len(d["people"]), d["count"]) == (progress.MAX_ROWS, progress.MAX_ROWS + 5)


def test_surveys_progress_Q8_hr_nav_links_progress():
    # rule: Q8
    from veilback.web.screens.shell import nav_groups
    hrefs = [i["href"] for g in nav_groups({"surveys_hr"}, "/app/") for i in g["items"]]
    assert "/app/admin/progress" in hrefs


def test_closed_cycle_shows_finished_not_days_left():  # click-fix 8
    from datetime import datetime, timezone
    from veilback.web.screens.progress import deadline_line
    closes, now = datetime(2027, 1, 20, tzinfo=timezone.utc), datetime(2027, 1, 10, tzinfo=timezone.utc)
    assert deadline_line(closes, now) == "Дедлайн 20.01.2027 · 10 дн. до завершення"
    assert deadline_line(closes, now, status="closed") == "Завершено"
    assert deadline_line(closes, now, status="released") == "Завершено"  # a released cycle is finished too


def test_a_pulse_wave_id_has_no_360_progress_page(client, monkeypatch):
    monkeypatch.setattr(progress.repo_progress, "list_cycles", lambda conn: [])  # the real one filters kind = '360'
    sign_in(client, "ann@x.test")
    assert client.get(f"/app/admin/progress/{CID}").status_code == 404
