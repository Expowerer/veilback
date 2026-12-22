"""Executive heatmap (RULES M): k thresholds, no totals, scope, 9-box demo only in test mode. No DB (patched queries)."""
import contextlib
import dataclasses
import re
import uuid

import pytest
from fastapi.testclient import TestClient

from veilback.web import repo_heatmap, web
from veilback.web.screens import heatmap
from veilback.web.web import create_app
from test_surveys_web_shell import SETTINGS, client, repo, msal, sign_in  # noqa: F401  (fixtures)

Q = [{"question_id": "q1", "text": "Комунікація: чіткість"}, {"question_id": "q2", "text": "Взаємодія"}]


def rep(dept, q1, q2=None):
    shown = lambda m: {"shown": m is not None, **({"mean": m} if m is not None else {})}
    return {"department": dept, "payload": {"questions": [{"question": "q1", "average": shown(q1)},
                                                         {"question": "q2", "average": shown(q2)}]}}


REPORTS = [rep("Backend", m, 4.0) for m in (3.0, 4.0, 5.0)] + [rep("QA", 2.0, 2.0), rep("QA", 2.0, 2.0)] + [
    rep("Mobile", m, q2) for m, q2 in ((3.0, 3.0), (4.0, 4.0), (5.0, None))]


def test_surveys_heatmap_M1_department_under_k_is_one_hidden_row_without_n():
    rows = {r["team"]: r for r in heatmap.heatmap(Q, REPORTS)}
    assert rows["Backend"]["n"] == 3 and rows["Backend"]["cells"][0] == {"text": "4.0", "cls": "h4"}
    assert rows["QA"] == {"team": "QA", "n": None, "hidden": True, "cells": []}


def test_surveys_heatmap_M2_cell_under_k_shown_averages_is_blank():
    mobile = {r["team"]: r for r in heatmap.heatmap(Q, REPORTS)}["Mobile"]
    assert mobile["cells"][0]["text"] == "4.0" and mobile["cells"][1] is None  # q2: only 2 shown averages


@pytest.fixture(autouse=True)
def no_switcher(monkeypatch, request):
    if "web" not in request.fixturenames:  # a database test reads the real list
        monkeypatch.setattr(repo_heatmap, "released_cycles", lambda conn: [])


@pytest.fixture
def real_cycle(monkeypatch):
    monkeypatch.setattr(repo_heatmap, "latest_cycle", lambda conn, cycle=None: {"id": uuid.uuid4(), "name": "TEST H2"})
    monkeypatch.setattr(repo_heatmap, "load", lambda conn, cid: (Q, REPORTS))
    monkeypatch.setattr(repo_heatmap, "load_nine", lambda conn, cid: [])


def get(client, msal, repo, scopes, path="/app/heatmap"):
    repo.scopes["ann@x.test"] = set(scopes)
    sign_in(client, msal)
    return client.get(path)


def test_surveys_heatmap_M3_M5_scopes_and_no_total_row(client, msal, repo, real_cycle):  # rule: M3
    assert get(client, msal, repo, set()).status_code == 403
    assert get(client, msal, repo, {"surveys_admin"}).status_code == 403  # admin alone does not open it
    text = get(client, msal, repo, {"surveys_exec"}).text
    assert "<b>Backend</b>" in text and "замало даних" in text and "демо-дані" not in text
    assert not re.search(r"Разом|Загалом|Середнє по", text) and text.count("<tr>") == 1 + 3  # header + 3 departments
    assert get(client, msal, repo, {"surveys_hr"}, "/app/heatmap?cycle=not-a-uuid").status_code == 422


def test_surveys_heatmap_M4_M6_empty_state_and_demo_only_in_test_mode(monkeypatch, msal, repo):
    monkeypatch.setattr(repo_heatmap, "latest_cycle", lambda conn, cycle=None: None)
    monkeypatch.setattr(web, "list_test_users", lambda conn: [{"work_email": "ann@x.test", "display_name": "Ann"}])
    repo.scopes["ann@x.test"] = {"surveys_hr"}
    real = TestClient(create_app(SETTINGS, connect=contextlib.nullcontext, repo=repo, msal_app=msal),
                      base_url="https://surveys.test", follow_redirects=False)
    sign_in(real, msal)
    assert "Опублікованих звітів ще немає" in real.get("/app/heatmap").text
    text = real.get("/app/heatmap?tab=nb").text
    assert "Опублікованого циклу ще немає" in text and "Потенційні зірки" not in text
    test = TestClient(create_app(dataclasses.replace(SETTINGS, test_mode=True), connect=contextlib.nullcontext, repo=repo),
                      base_url="http://localhost", follow_redirects=False)
    csrf = re.search(r'name="csrf" value="([^"]+)"', test.get("/app/login").text).group(1)
    test.post("/app/test-login", data={"email": "ann@x.test", "csrf": csrf})
    assert "демо-дані" in test.get("/app/heatmap").text  # the demo heatmap stays; the 9-box has no demo grid any more
    assert "Потенційні зірки" not in test.get("/app/heatmap?tab=nb").text


def test_surveys_heatmap_R6_exec_scope_opens_it_a_manager_never(client, msal, repo, real_cycle):  # rule: R6
    assert get(client, msal, repo, {"surveys_exec"}).status_code == 200
    assert get(client, msal, repo, {"surveys_exec"}, "/app/heatmap?tab=nb").status_code == 200
    assert get(client, msal, repo, set()).status_code == 403  # a manager has no scope: participants carry no right here
