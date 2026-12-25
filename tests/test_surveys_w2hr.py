"""HR outputs of a published cycle: the whole-cycle CSV, the summary made from heatmap cells, the calibration hints.
The last test needs a throwaway Postgres (VEILBACK_TEST_PG_ADMIN_URL)."""
import contextlib
import csv
import io
import json
import uuid

import pytest
from fastapi.testclient import TestClient
from psycopg.rows import dict_row

from sealed import sealed
from test_pulse_migrations import ADMIN_URL, admin, as_role, dbname  # noqa: F401  (fresh database per module)
from test_surveys_cycle_setup import FakeRepo
from test_surveys_report import SETTINGS
from test_surveys_web_shell import STATE, FakeMsal
from veilback.core.cycle_summary import calibration_hints, summary
from veilback.web import holders, repo_heatmap, repo_report, testkeys
from veilback.web.screens import cycle_export, heatmap, results
from veilback.web.web import create_app

needs_db = pytest.mark.skipif(not ADMIN_URL, reason="VEILBACK_TEST_PG_ADMIN_URL not set")
CID = uuid.UUID("00000000-0000-4000-8000-0000000c5f00")
SCOPES = {"hr@x.test": {"surveys_hr"}, "adm@x.test": {"surveys_admin"}, "exec@x.test": {"surveys_exec"}, "eve@x.test": set()}


def shown(mean, n=3):
    return {"shown": True, "mean": mean, "n": n}


def payload(avg, manager=None, peer=None):
    groups = {"self": shown(avg, 1), "manager": shown(manager, 1) if manager else {"shown": False},
              "peer": shown(peer) if peer else {"shown": False}}
    return {"questions": [{"question": "q1", "groups": groups, "average": shown(avg),
                           "comments": {"peer": ["=таємний коментар"]}}],
            "total": {"groups": groups, "average": shown(avg)}}


def test_summary_is_made_of_shown_cells_only():
    questions = [{"text": "A", "competency": "Команда"}, {"text": "B", "competency": "команда "},
                 {"text": "C"}, {"text": "D"}]
    cell = lambda v: None if v is None else {"text": f"{v:.1f}"}
    heat = [{"team": "Dev", "n": 4, "hidden": False, "cells": [cell(4.0), cell(5.0), cell(3.0), None]},
            {"team": "QA", "n": 3, "hidden": False, "cells": [cell(3.0), None, cell(3.4), None]},
            {"team": "Small", "n": None, "hidden": True, "cells": []}]
    got = summary(questions, heat)
    assert (got["teams"], got["hidden_teams"], got["reports"]) == (2, 1, 7)
    items = {x["title"]: x for x in got["strong"] + got["weak"]}
    assert set(items) == {"Команда", "C"}  # D has no shown cell; the two spellings are one competency
    assert items["Команда"]["mean"] == 3.8 and items["Команда"]["gap"] == 1.5 and items["C"]["gap"] == 0.4
    assert [x["title"] for x in got["strong"]] == ["Команда"] and [x["title"] for x in got["weak"]] == ["C"]
    assert got["gaps"][0]["high"] == ("Dev", 4.5) and got["gaps"][0]["low"] == ("QA", 3.0)


def test_summary_never_lists_equal_shown_figures_as_strength_and_growth_area():  # 11.8
    def one_team(*means):
        cells = [{"text": f"{m:.1f}"} for m in means]
        return summary([{"text": str(i)} for i in range(len(means))],
                       [{"team": "Dev", "n": 4, "hidden": False, "cells": cells}])

    got = one_team(4.0, 3.6, 3.6, 3.6)
    assert [x["mean"] for x in got["strong"]] == [4.0] and [x["mean"] for x in got["weak"]] == [3.6, 3.6, 3.6]
    mixed = one_team(4.5, 4.0, 4.0, 3.0)
    assert [x["mean"] for x in mixed["strong"]] == [4.5, 4.0] and [x["mean"] for x in mixed["weak"]] == [3.0]
    flat = one_team(3.6, 3.6)
    assert (flat["strong"], flat["weak"], len(flat["plain"])) == ([], [], 2)


def test_hints_flag_both_extremes_and_drop_small_managers():
    got = calibration_hints([("high", 5.0)] * 3 + [("low", 2.0)] * 3 + [("two", 4.0)] * 2)
    assert got["company"] == 3.6 and got["few"] == 1
    assert {r["manager"]: (r["mean"], r["flag"]) for r in got["rows"]} == {"high": (5.0, "high"), "low": (2.0, "low")}
    assert calibration_hints([("a", 5.0), ("a", 4.0)]) is None


def test_hints_use_only_a_single_manager_with_a_shown_figure():
    reports = [{"reviewee": f"p{i}@x.test", "payload": payload(4.0, manager=5.0)} for i in range(3)]
    reports.append({"reviewee": "two@x.test", "payload": payload(4.0, manager=1.0)})  # two managers: not in `managers`
    reports.append({"reviewee": "hid@x.test", "payload": payload(4.0)})
    managers = [{"reviewee": r["reviewee"], "manager": "m@x.test", "name": "Manager M"} for r in reports
                if not r["reviewee"].startswith("two")]
    got = results.manager_hints(reports, lambda: managers)
    assert [(r["name"], r["n"], r["mean"]) for r in got["rows"]] == [("Manager M", 3, 5.0)] and got["company"] == 5.0


def signed_in(monkeypatch, email, level="full", status="released"):
    audits = []
    monkeypatch.setattr(cycle_export, "load_cycle", lambda conn, cid: {
        "id": CID, "name": "H2", "status": status, "report_access_level": level})
    monkeypatch.setattr(cycle_export, "load_reports", lambda conn, cid: [
        {"reviewee": "a@x.test", "name": "Анна", "department": "Dev", "payload": payload(4.2, manager=4.0),
         "calibrated": 4.5}])
    monkeypatch.setattr(repo_report, "get_questions", lambda conn, cid: [
        {"question_id": "q1", "text": "Чіткість", "competency": "Комунікація"}])
    monkeypatch.setattr(repo_report, "assigned_roles", lambda conn, cid, who: {"self": 1, "manager": 1, "peer": 2})
    monkeypatch.setattr(testkeys, "is_flagged", lambda conn, cid: False)
    monkeypatch.setattr(holders, "audit", lambda conn, *a: audits.append(a))
    repo, msal = FakeRepo(), FakeMsal()
    repo.scopes = SCOPES
    client = TestClient(create_app(SETTINGS, connect=contextlib.nullcontext, repo=repo, msal_app=msal),
                        base_url="https://surveys.test", follow_redirects=False)
    msal.email = email
    client.get("/app/login")
    client.get("/app/auth/callback", params={"state": STATE, "code": "c"})
    return client, audits


def test_cycle_csv_one_value_per_column_no_comments_one_audit_row(monkeypatch):
    client, audits = signed_in(monkeypatch, "hr@x.test")
    response = client.get(f"/app/results/export.csv?cycle={CID}")
    assert response.status_code == 200 and response.content.startswith(b"\xef\xbb\xbf")
    rows = list(csv.reader(io.StringIO(response.content.decode("utf-8-sig")), delimiter=";"))
    head = rows.index(list(cycle_export.HEAD))
    question, competency, total = rows[head + 1:]
    assert question[:8] == ["Анна", "Dev", "Комунікація", "Чіткість", "4,2", "4,2", "4,0", question[7]]
    assert "щонайменше 3" in question[7] and question[9] == "так"  # hidden peers: words, never a number
    assert competency[3] == "Разом за компетенцією" and total[3] == "Загалом" and total[10] == "4,5"
    assert "таємний" not in response.text
    assert audits == [(CID, "cycle_export", "hr@x.test", "report 360 cycle csv; reports: 1")]


@pytest.mark.parametrize("email, level, status", [
    ("adm@x.test", "full", "released"), ("exec@x.test", "full", "released"), ("eve@x.test", "full", "released"),
    ("hr@x.test", "share", "released"), ("hr@x.test", "view", "released"), ("hr@x.test", "full", "closed")])
def test_cycle_csv_refused(monkeypatch, email, level, status):
    client, audits = signed_in(monkeypatch, email, level, status)
    assert client.get(f"/app/results/export.csv?cycle={CID}").status_code == 403
    assert audits == []


def test_summary_tab_and_hints_card_render(monkeypatch):
    client, _ = signed_in(monkeypatch, "exec@x.test")
    monkeypatch.setattr(repo_heatmap, "latest_cycle", lambda conn, cycle=None: {"id": CID, "name": "H2"})
    monkeypatch.setattr(repo_heatmap, "released_cycles", lambda conn: [])
    monkeypatch.setattr(repo_heatmap, "load", lambda conn, cid, *_: (
        [{"question_id": "q1", "text": "Чіткість", "competency": "Комунікація"}],
        [{"department": "Dev", "payload": payload(4.0)} for _ in range(3)]
        + [{"department": "Solo", "payload": payload(1.0)}]))
    text = client.get("/app/heatmap?tab=sum").text
    assert "Підсумок циклу для керівництва" in text and "Комунікація: 4.0" in text and "Solo" not in text
    assert heatmap.TABS[-1][0] == "sum"
    client, _ = signed_in(monkeypatch, "hr@x.test")
    monkeypatch.setattr(results, "latest_cycle", lambda conn, cycle=None: {
        "id": CID, "name": "H2", "status": "released", "real_run": False, "report_access_level": "full"})
    monkeypatch.setattr(results, "result_cycles", lambda conn: [])
    monkeypatch.setattr(results, "load", lambda conn, cid: ([], [
        {"reviewee": f"p{i}@x.test", "name": f"P{i}", "payload": payload(4.0, manager=5.0), "released_at": None}
        for i in range(3)]))
    monkeypatch.setattr(results, "load_unanswered", lambda conn, cid: [])
    monkeypatch.setattr(results.repo_viewlog, "openings", lambda conn, cid: [])
    monkeypatch.setattr(results, "load_managers", lambda conn, cid: [
        {"reviewee": f"p{i}@x.test", "manager": "m@x.test", "name": "Manager M"} for i in range(3)])
    assert "Manager M" not in client.get("/app/results?tab=cal").text  # no list of managers by their scores by default
    client.app.state.manual_scores = True
    assert "Підказки для калібрування" in client.get("/app/results?tab=cal").text
    assert "Manager M" in client.get("/app/results?tab=cal").text
    release = client.get("/app/results?tab=rel").text
    assert f"/app/results/export.csv?cycle={CID}" in release and "Manager M</td>" not in release


@needs_db
def test_the_web_role_can_run_the_queries_and_write_the_audit_row(admin, as_role):  # noqa: F811
    cid = uuid.uuid4()
    admin.execute("INSERT INTO cycle (id, name, closes_at, report_access_level) VALUES (%s, 'TEST w2hr', now() + "
                  "interval '5 days', 'full')", (cid,))
    admin.execute("INSERT INTO cycle_question (cycle_id, position, question_id, text, competency) "
                  "VALUES (%s, 1, 'q1', 'Чіткість', 'Комунікація')", (cid,))
    for reviewee, reviewer in (("a@x.test", "M@x.test"), ("b@x.test", "m@x.test"), ("c@x.test", "m@x.test"),
                               ("c@x.test", "n@x.test")):
        admin.execute("INSERT INTO participant (cycle_id, reviewee, reviewer, role, approved) "
                      "VALUES (%s, %s, %s, 'manager', true)", (cid, reviewee, reviewer))
    admin.execute("UPDATE cycle SET status = 'launched' WHERE id = %s", (cid,))
    admin.execute("UPDATE cycle SET status = 'closed' WHERE id = %s", (cid,))
    admin.execute("INSERT INTO report (cycle_id, reviewee, payload) VALUES (%s, 'a@x.test', %s)",
                  (cid, sealed(admin, cid, "a@x.test", payload(4.0, manager=4.0))))
    with as_role("surveys_web") as conn:
        conn.row_factory = dict_row
        assert cycle_export.load_cycle(conn, cid)["report_access_level"] == "full"
        assert cycle_export.load_reports(conn, cid) == []  # not published: nothing to export
        assert sorted((m["reviewee"], m["manager"]) for m in results.load_managers(conn, cid)) == [
            ("a@x.test", "m@x.test"), ("b@x.test", "m@x.test")]  # c has two managers
        assert repo_heatmap.load(conn, cid)[0][0]["competency"] == "Комунікація"
        holders.audit(conn, cid, cycle_export.AUDIT_ACTION, "hr@x.test", "report 360 cycle csv; reports: 0")
    assert admin.execute("SELECT count(*) FROM cycle_audit WHERE cycle_id = %s AND action = 'cycle_export'",
                         (cid,)).fetchone()[0] == 1
