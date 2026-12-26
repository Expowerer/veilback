"""SURVEYS_MANUAL_SCORES (default off): no screen offers a change of a score by hand and the save route refuses, while a
value stored earlier stays visible as changed. Plus the guard that the outside AI never touches a number."""
import copy
import uuid

import pytest
from fastapi.testclient import TestClient  # noqa: F401  (the shared fixtures need it)

from veilback.core.run_mode import manual_scores_enabled
from veilback.jobs.ai_paraphrase import Paraphraser
from veilback.web import repo_calibrate, repo_heatmap, repo_viewlog
from veilback.web.screens import results, team
from veilback.web.settings import Settings
from test_surveys_results import CID, no_switcher, real_cycle  # noqa: F401  (fixtures)
from test_surveys_web_shell import client, csrf_of, msal, repo, sign_in  # noqa: F401  (fixtures)


def as_hr(client, msal, repo, path):
    repo.scopes["ann@x.test"] = {"surveys_hr"}
    sign_in(client, msal)
    return client.get(path)


def test_the_switch_is_off_unless_it_is_exactly_1():
    assert manual_scores_enabled({"SURVEYS_MANUAL_SCORES": "1"}) is True
    for env in ({}, {"SURVEYS_MANUAL_SCORES": "0"}, {"SURVEYS_MANUAL_SCORES": "true"}, {"SURVEYS_MANUAL_SCORES": "on"}):
        assert manual_scores_enabled(env) is False
    assert Settings("d", "c", "t", "s", "k" * 32, "https://surveys.test").manual_scores is False


def test_off_the_results_screen_offers_no_change_and_publication_stays(client, msal, repo, real_cycle):  # noqa: F811
    page = as_hr(client, msal, repo, "/app/results?tab=cal").text
    assert "Оцінки за циклом" in page and "<b>a0</b>" in page
    for gone in ("алібрув", "<select", "results/calibrate", 'name="w:', 'id="hints"', "Причина зміни"):
        assert gone not in page
    release = client.get("/app/results?tab=rel").text
    assert "алібрув" not in release and "results/release" in release


def test_off_a_hand_made_post_is_refused(client, msal, repo, monkeypatch):  # noqa: F811
    saved = []
    monkeypatch.setattr(repo_calibrate, "save_calibration", lambda *a: saved.append(a))
    as_hr(client, msal, repo, "/app/")
    r = client.post("/app/results/calibrate",
                    data={"csrf": csrf_of(client), "cycle": str(CID), "c:a0@x.test": "5.0", "w:a0@x.test": "x"})
    assert r.status_code == 403 and not saved


def test_off_a_value_stored_earlier_stays_marked(client, msal, repo, real_cycle, monkeypatch):  # noqa: F811
    questions, reports = results.load(None, CID)
    stored = [dict(reports[0], calibrated="4.8", calibration_reason="stored reason"), *reports[1:]]
    monkeypatch.setattr(results, "load", lambda conn, cid: (questions, stored))
    page = as_hr(client, msal, repo, "/app/results?tab=cal").text
    assert 'id="stored-manual"' in page and "Після калібрування" in page and "4.8" in page and "stored reason" in page
    assert "<select" not in page and "results/calibrate" not in page


def test_the_team_list_marks_a_value_changed_by_hand():
    base = {"display_name": "Ann Bee", "released": True, "released_at": __import__("datetime").date(2026, 12, 1),
            "payload": {"total": {"average": {"shown": True, "mean": 3.0}}}, "acknowledged_at": None,
            "cycle_id": uuid.uuid4(), "link_key": uuid.uuid4(), "reviewee": "a@x.test", "email": "a@x.test"}
    assert team.report_row(dict(base, calibrated=4.5))["by_hand"] is True
    assert team.report_row(dict(base, calibrated=None))["by_hand"] is False


class Meddling:
    """An outside model that answers every request with scores."""

    def complete(self, system, text, max_tokens=None):
        return '{"average": 5, "score": 5}', 1


@pytest.mark.parametrize("themes", (False, True))
def test_the_ai_step_changes_comments_only_never_a_number(themes):
    cell = {"shown": True, "mean": 2.4, "n": 6}
    block = {"question": "q1", "groups": {"peer": cell}, "average": cell, "comments": {"peer": list("abcdef")}}
    payload = {"questions": [block], "total": {"question": "TOTAL", "groups": {"peer": cell}, "average": cell, "comments": {}}}
    before = copy.deepcopy(payload)
    Paraphraser(Meddling(), themes=themes).apply_all([payload])
    for new, old in zip([*payload["questions"], payload["total"]], [*before["questions"], before["total"]]):
        assert {k: v for k, v in new.items() if k not in ("comments", "comment_src", "themes")} \
            == {k: v for k, v in old.items() if k != "comments"}


def test_the_9box_names_a_person_whose_result_was_changed_by_hand(client, msal, repo, monkeypatch):  # noqa: F811
    avg = {"shown": True, "mean": 3.0}
    rows = [{"reviewee": f"a{i}@x.test", "person_key": f"pk{i}", "name": f"Person{i}", "potential": "mid",
             "calibrated": 4.5 if i == 0 else None, "payload": {"total": {"average": avg}}, "department": "QA"}
            for i in range(2)]
    monkeypatch.setattr(repo_heatmap, "latest_cycle", lambda conn, cycle=None: {"id": CID, "name": "TEST H2"})
    monkeypatch.setattr(repo_heatmap, "load", lambda conn, cid, *_: ([], rows))
    monkeypatch.setattr(repo_heatmap, "load_nine", lambda conn, cid: rows)
    monkeypatch.setattr(repo_heatmap, "released_cycles", lambda conn: [])
    monkeypatch.setattr(repo_viewlog, "record", lambda *a: None)
    page = as_hr(client, msal, repo, "/app/heatmap?tab=nb").text
    assert "Person0 (після калібрування)" in page and "Person1 (після" not in page and 'id="stored-manual"' in page
