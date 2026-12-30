"""Dev-only fake fill (RULES Q10): the route's gates and the pure planning/answer rules. The real ballot path is on the
Postgres tier (tests/integration/test_surveys_dev_fake_fill_db.py)."""
import dataclasses
import random
import uuid

import pytest
from fastapi.testclient import TestClient

from veilback.jobs import aggregate_destroy, unlock_worker
from veilback.web import dev_fake_fill
from veilback.web.screens import progress
from older_cycle import decided
from sealed import opened
import test_surveys_testkeys_walk as walk
from test_surveys_testkeys import conns, dbname  # noqa: F401  (module fixtures)
from test_surveys_view_as import ADMIN, DEV, SETTINGS, csrf_of, make, msal, sign_in, start  # noqa: F401  (fixtures)

CID = uuid.uuid4()
FILL = dataclasses.replace(DEV, test_fill=True)  # SURVEYS_TEST_FILL=1


def cycle(status="launched"):
    return {"id": CID, "name": "TEST Річне ревʼю", "status": status, "launched_at": None, "closes_at": None}


@pytest.fixture
def state(monkeypatch):
    monkeypatch.setattr("veilback.web.screens.progress.announce_state", lambda conn, cid: None)
    monkeypatch.setattr("veilback.web.cycle_access.without_administrator", lambda conn: [])  # 0207: a database read
    monkeypatch.setattr("veilback.web.cycle_frame.build", lambda *a: None)  # 022: the frame of the cycle reads the database
    s = {"cycle": cycle(), "started": []}
    monkeypatch.setattr(progress.form_changes, "waiting_count", lambda conn, cid, me: 0)  # 0328: a database read
    monkeypatch.setattr(progress.repo_progress, "list_cycles", lambda conn: [s["cycle"]])
    monkeypatch.setattr(progress.repo_progress, "get_cycle", lambda conn, cid: s["cycle"] if cid == CID else None)
    monkeypatch.setattr(progress.repo_progress, "reviewer_rows", lambda conn, cid: [])
    monkeypatch.setattr(progress.repo_progress, "fill_range", lambda conn, cid: None)
    monkeypatch.setattr(progress.repo_progress, "answers_warning", lambda conn, cid: None)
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
    c = make(msal, FILL)
    sign_in(c, msal, "ann@x.test")
    html = c.get(f"/app/admin/progress/{CID}").text
    assert "Dev: заповнити тестовими відповідями" in html and '<option value="70" selected>' in html
    state["cycle"] = cycle("closed")
    assert "заповнити тестовими відповідями" not in c.get(f"/app/admin/progress/{CID}").text


def test_q10_scope_state_and_share_gates(msal, state):  # rule: Q10
    c = make(msal, FILL)
    sign_in(c, msal, "bob@x.test")  # surveys_exec only
    assert press(c).status_code == 403
    c = make(msal, FILL)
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
    c = make(msal, FILL)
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


# rule: J7, Q10 (role question sets): the real fake-fill path on a role-split cycle, then aggregation: nothing rejected
@walk.db
def test_q10_fake_fill_of_a_role_split_cycle_aggregates_with_nothing_rejected(conns, dbname, monkeypatch):  # noqa: F811
    admin, web, agg = conns
    if not admin.execute("SELECT 1 FROM information_schema.columns WHERE table_name = 'cycle_question' "
                         "AND column_name = 'roles'").fetchone():
        admin.execute("ALTER TABLE cycle_question ADD COLUMN roles text[] NOT NULL DEFAULT '{self,manager,peer,report}'")
    client = walk.make_app(web, enabled=True)
    cid = walk.seed_cycle(admin, "TEST role split")
    admin.execute("UPDATE cycle_question SET roles = '{self}' WHERE cycle_id = %s", (cid,))
    admin.execute("INSERT INTO cycle_question (cycle_id, position, question_id, roles) VALUES (%s, 2, 'q2', '{peer}')",
                  (cid,))
    decided(admin, cid)
    assert client.post(f"/app/admin/cycles/{cid}/launch", data={"test_keys": "1"},
                       headers=walk.as_(walk.ADMIN)).status_code == 303
    rng = random.Random(3)
    app, batcher, pool = walk.relay_for(dbname, monkeypatch)
    with TestClient(app) as rc:
        ctx = dev_fake_fill.load_context(web, cid)
        for reviewer, role in [(walk.ANN, "self"), *[(p, "peer") for p in walk.PEERS]]:
            assert dev_fake_fill.fill_one(
                web, ctx, walk.MASTER, cid, {"reviewer": reviewer, "reviewee": walk.ANN, "role": role}, 0.0, rng,
                post=lambda body: rc.post("/b/submit", content=body).json()["status"]) == "stored"
        assert client.post(f"/app/admin/cycles/{cid}/close", headers=walk.as_(walk.ADMIN)).status_code == 303
        batcher.flush_cycle(str(cid))
    pool.close()
    aggregate_destroy.reshuffle(agg, str(cid))
    assert client.post(f"/app/unlock/{cid}/open", headers=walk.as_(walk.ADMIN)).status_code == 303
    wid = str(admin.execute("SELECT id FROM unlock_window WHERE cycle_id = %s", (cid,)).fetchone()[0])
    priv, _ = unlock_worker.start(agg, wid, "test-image")
    assert client.post(f"/app/unlock/{cid}/test-keys", headers=walk.as_(walk.ADMIN)).status_code == 303
    assert unlock_worker.poll_once(agg, wid, priv) == "done"
    assert admin.execute("SELECT received, rejected FROM published_counts WHERE cycle_id = %s",
                         (cid,)).fetchone() == (4, 0)
    who, stored = admin.execute("SELECT reviewee, payload FROM report WHERE cycle_id = %s", (cid,)).fetchone()
    q1, q2 = opened(admin, cid, who, stored)["questions"]
    assert q1["groups"]["self"]["shown"] and q1["groups"]["peer"] == {"shown": False, "asked": False}
    assert q2["groups"]["peer"]["n"] == 3 and q2["groups"]["self"] == {"shown": False, "asked": False}
