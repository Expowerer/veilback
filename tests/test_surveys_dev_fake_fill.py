"""Dev-only fake fill (RULES Q10): the route's gates and the pure planning/answer rules. The real ballot path is on the
Postgres tier (tests/integration/test_surveys_dev_fake_fill_db.py)."""
import dataclasses
import random
import uuid

import pytest

from veilback.web import dev_fake_fill
from veilback.web.screens import progress
from test_surveys_view_as import ADMIN, DEV, SETTINGS, csrf_of, make, msal, sign_in, start  # noqa: F401  (fixtures)

CID = uuid.uuid4()


def cycle(status="launched"):
    return {"id": CID, "name": "TEST Річне ревʼю", "status": status, "launched_at": None, "closes_at": None}


@pytest.fixture
def state(monkeypatch):
    s = {"cycle": cycle(), "started": []}
    monkeypatch.setattr(progress.repo_progress, "list_cycles", lambda conn: [s["cycle"]])
    monkeypatch.setattr(progress.repo_progress, "get_cycle", lambda conn, cid: s["cycle"] if cid == CID else None)
    monkeypatch.setattr(progress.repo_progress, "reviewer_rows", lambda conn, cid: [])
    monkeypatch.setattr(dev_fake_fill, "plan", lambda conn, cid, share: ["a", "b"])
    monkeypatch.setattr(dev_fake_fill, "audit", lambda conn, cid, actor, share, n: s.setdefault("audit", (actor, share, n)))
    monkeypatch.setattr(dev_fake_fill, "start_background", lambda connect, key, cid, todo: s["started"].append(todo) or True)
    return s


def press(c, share="70", who="ann@x.test"):
    return c.post(f"/app/admin/progress/{CID}/fake-fill", data={"csrf": csrf_of(c), "share": share})


def test_q10_off_dev_there_is_no_button_and_the_route_is_404(msal, state):  # rule: Q10
    c = make(msal, SETTINGS)
    sign_in(c, msal, "ann@x.test")
    assert "заповнити тестовими відповідями" not in c.get(f"/app/admin/progress/{CID}").text
    assert press(c).status_code == 404 and state["started"] == []


def test_q10_dev_shows_the_button_only_while_launched_and_default_share_is_70(msal, state):  # rule: Q10
    c = make(msal)
    sign_in(c, msal, "ann@x.test")
    html = c.get(f"/app/admin/progress/{CID}").text
    assert "Dev: заповнити тестовими відповідями" in html and '<option value="70" selected>' in html
    state["cycle"] = cycle("closed")
    assert "заповнити тестовими відповідями" not in c.get(f"/app/admin/progress/{CID}").text


def test_q10_scope_state_and_share_gates(msal, state):  # rule: Q10
    c = make(msal)
    sign_in(c, msal, "bob@x.test")  # surveys_exec only
    assert press(c).status_code == 403
    c = make(msal)
    sign_in(c, msal, "ann@x.test")
    for status in ("draft", "closed"):
        state["cycle"] = cycle(status)
        assert press(c).status_code == 409
    state["cycle"] = cycle()
    assert press(c, "50").status_code == 400 and state["started"] == []
    r = press(c, "30")
    assert r.status_code == 303 and r.headers["location"].endswith("?fakefill=started")
    assert state["started"] == [["a", "b"]] and state["audit"] == ("ann@x.test", 30, 2)


def test_q10_refused_while_viewing_as_someone(msal, state):  # rule: Q10, W7
    c = make(msal)
    sign_in(c, msal, ADMIN)
    start(c, "ann@x.test")
    assert press(c).status_code == 403 and state["started"] == []


def test_q10_target_count_tops_up_to_the_share_of_all_forms():  # rule: Q10
    assert dev_fake_fill.target_count(10, 0, 70) == 7
    assert dev_fake_fill.target_count(10, 7, 70) == 0  # a second press at the same share adds nothing
    assert dev_fake_fill.target_count(10, 7, 100) == 3
    assert dev_fake_fill.target_count(3, 0, 30) == 1 and dev_fake_fill.target_count(10, 9, 30) == 0


class _Rows:
    def __init__(self, rows):
        self.rows = rows

    def fetchall(self):
        return self.rows


class _Conn:
    def __init__(self, rows):
        self.rows = rows

    def execute(self, sql, params=()):
        return _Rows(self.rows)


def test_q10_plan_skips_done_assignments_and_respects_the_share():  # rule: Q10
    rows = [{"reviewer": f"r{i}@x", "reviewee": "b@x", "role": "peer", "done": i < 4} for i in range(10)]
    todo = dev_fake_fill.plan(_Conn(rows), CID, 70, random.Random(1))
    assert len(todo) == 3 and all(int(a["reviewer"][1]) >= 4 for a in todo)  # 7 of 10 in total, 4 already done
    assert len(dev_fake_fill.plan(_Conn(rows), CID, 100, random.Random(1))) == 6


def test_q10_answers_are_valid_scores_comments_only_where_allowed_and_bias_moves_the_level():  # rule: Q10
    qs = [{"question_id": f"q{i}", "has_comment": i % 2 == 0} for i in range(40)]
    rng = random.Random(7)
    high, low = dev_fake_fill.make_answers(rng, qs, 1.0), dev_fake_fill.make_answers(rng, qs, -1.0)
    for a in high + low:
        assert type(a["score"]) is int and 1 <= a["score"] <= 5
        assert "comment" not in a or (a["q"] in {q["question_id"] for q in qs if q["has_comment"]} and a["comment"] in dev_fake_fill.COMMENTS)
    assert sum(a["score"] for a in high) > sum(a["score"] for a in low)
    assert any("comment" in a for a in high) and not all("comment" in a for a in high)  # some empty, some canned
