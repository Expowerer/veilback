"""Progress screen: scope gate, participation maths, no answer content. Rows come from a fake of repo_progress."""
import contextlib
import re
import uuid
from datetime import date

import pytest
from fastapi.testclient import TestClient

from veilback.web.screens import progress
from veilback.web.web import create_app
from test_surveys_cycle_setup import SETTINGS, FakeCycles, FakeRepo
from test_surveys_web_shell import STATE, FakeMsal

CID = uuid.uuid4()
CYCLE = {"id": CID, "name": "Річне ревʼю", "status": "launched", "launched_at": None, "closes_at": None}
ROWS = [
    {"email": "a@x.test", "name": "Оксана Мельник", "department": "QA"},
    {"email": "b@x.test", "name": "Ірина Бондар", "department": "QA"},
    {"email": "c@x.test", "name": "Олена Ткачук", "department": None},
]

FILL = {"range": "half", "day": date(2027, 1, 12)}


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setattr(progress.repo_progress, "list_cycles", lambda conn: [CYCLE])
    monkeypatch.setattr(progress.repo_progress, "get_cycle", lambda conn, cid: CYCLE if cid == CID else None)
    monkeypatch.setattr(progress.repo_progress, "reviewer_rows", lambda conn, cid: ROWS)
    monkeypatch.setattr(progress.repo_progress, "fill_range", lambda conn, cid: FILL)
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


@pytest.mark.parametrize("status", ["launched", "closed", "released"])
def test_N8_one_wide_range_and_no_state_of_a_person_during_the_cycle_and_after_it(client, monkeypatch, status):  # rule: N8, Q9
    monkeypatch.setattr(progress.repo_progress, "get_cycle", lambda conn, cid: dict(CYCLE, status=status))
    sign_in(client, "ann@x.test")
    html = client.get(f"/app/admin/progress/{CID}").text
    assert "Близько половини або більше" in html and "Пораховано 12.01.2027" in html and "Оксана Мельник" in html
    for gone in ("%", "Завершив", "В процесі", "Статус", "Без жодної", "Розпочато", 'class="bar', "Закрито без відповіді"):
        assert gone not in html.split('id="fill-range"')[1], gone


def test_no_range_before_the_first_count_and_in_a_small_cycle():
    assert progress.build(ROWS)["overall_label"] == "Ще не пораховано"
    assert progress.build(ROWS, {"range": "few", "day": date(2027, 1, 12)})["overall_label"] == "Не показується"
    d = progress.build(ROWS, FILL)
    assert set(d) == {"fill", "overall_label", "counted_on", "count", "people"}
    assert all(set(x) == {"name", "initials", "team", "left"} for x in d["people"])


def test_Q7_admin_sees_the_screen_with_the_mock_blocks(client, monkeypatch):  # rule: Q2, Q7
    monkeypatch.setattr(progress.repo_progress, "get_cycle", lambda conn, cid: dict(CYCLE, status="closed"))
    sign_in(client, "ann@x.test")
    assert client.get("/app/admin/progress").headers["location"] == f"/app/admin/progress/{CID}"
    html = client.get(f"/app/admin/progress/{CID}").text
    for text in ("<h1>Річне ревʼю</h1>", "Хід збору", "Надіслані форми", "Оксана Мельник"):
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


def test_Q2_repo_reads_no_answer_tables():  # rule: Q2
    import inspect
    from veilback.web import repo_progress
    src = inspect.getsource(repo_progress).lower()
    assert "p.done" not in src and "where done" not in src  # 0180: the page counts nothing at the moment it is opened
    for table in ("submission", "spent_token", "ballot", "report", "issuance"):
        assert f"from {table}" not in src and f"join {table}" not in src


def test_Q6_row_cap_keeps_the_true_count(monkeypatch):  # rule: Q6
    rows = [{"email": str(i), "name": f"P {i}", "department": None}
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
