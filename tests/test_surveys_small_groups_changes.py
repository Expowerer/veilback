"""The switches `small_groups` and `form_changes` together (and the second one alone): a cancelled form or a removed
colleague never makes a group small or shown, so nobody learns whether the one who is left has answered."""
import json
import random
from datetime import datetime, timezone

import pytest

from older_cycle import decided
from test_surveys_small_groups import WHO, sub
from test_surveys_testkeys import conns, db, dbname  # noqa: F401  (fixtures)
from test_surveys_testkeys_walk import ADMIN, ANN, MASTER, PEERS, as_, make_app, relay_for, seed_cycle
from veilback.core.report_build import build_reports
from veilback.jobs import aggregate_destroy, notify_sender, unlock_worker
from veilback.web import dev_fake_fill, report_seal
from veilback.web.screens import answer_form, report

CYCLE = "11111111-1111-1111-1111-111111111111"
FORM = [("q1", "Text")]


def made(subs, forms=5, **kw):
    assigned = {(WHO, r): forms for r in ("manager", "peer", "report")} | {(WHO, "manager"): 1}
    return build_reports(subs, cycle_id=CYCLE, questions=["q1"], manager_counts={WHO: 1}, assigned=assigned, k=3,
                         rng=random.Random(1), **kw)


def one(subs, **kw):
    return made(subs, **kw).reports.get(WHO)


@pytest.mark.parametrize("role", ["peer", "report"])
@pytest.mark.parametrize("others", [[], [sub("manager", 4)]], ids=["alone", "with the manager"])
def test_every_form_but_one_cancelled_the_report_is_the_same_whether_that_one_answered(role, others):
    how = {"small_groups": True, "cancelled": {(WHO, role): 4}}
    silent, answered = one(others, **how), one([*others, sub(role, 1, "quiet words")], **how)
    assert silent is not None and json.dumps(silent) == json.dumps(answered)
    cell = answered["questions"][0]["groups"][role]
    assert cell == {"shown": False} and answered["firm_groups"] is True
    assert report.why(report._cell(cell, role), role).startswith("приховано")


def test_a_touched_group_needs_three_again_and_the_other_group_keeps_the_rule():
    how = {"small_groups": True, "cancelled": {(WHO, "peer"): 1}}
    two = [sub("peer", 4), sub("peer", 2), sub("report", 5)]
    groups = one(two, **how)["questions"][0]["groups"]
    assert groups["peer"] == {"shown": False} and groups["report"] == {"shown": True, "mean": 5.0}
    assert one(two, **how)["total"]["average"]["mean"] == 5.0  # the hidden answers count nowhere
    three = one([*two, sub("peer", 3)], **how)["questions"][0]["groups"]["peer"]
    assert three == {"shown": True, "mean": 3.0}


def test_with_small_groups_no_band_says_how_many_answered():
    five = [sub("peer", s, q="q1", comment=str(s)) for s in (1, 2, 3, 4, 5)]
    assert "band" in one(five)["questions"][0]["groups"]["peer"]
    assert "band" not in one(five, small_groups=True)["questions"][0]["groups"]["peer"]


def test_form_changes_alone_keeps_no_number_and_no_band_for_the_touched_group_only():
    five = [sub("peer", s) for s in (1, 2, 3, 4)] + [sub("report", s, q="q1", comment=str(s)) for s in (1, 2, 3, 4, 5)]
    before = one(five)["questions"][0]["groups"]
    assert before["peer"]["n"] == 4 and before["report"]["n"] == 5 and before["report"]["band"]
    after = one(five, cancelled={(WHO, "peer"): 1})["questions"][0]["groups"]
    assert "n" not in after["peer"] and "band" not in after["peer"] and after["report"] == before["report"]
    assert "firm_groups" not in one(five, cancelled={})
    assert json.dumps(one(five)) == json.dumps(one(five, cancelled={}))  # nothing cancelled: the same bytes


def test_a_cancelled_form_does_not_count_as_given_out_for_a_summary():
    words = "one two three four five six"
    wrote = [sub("peer", 3, f"{words} {i}") for i in range(3)]

    def texts(**kw):
        return build_reports(wrote, cycle_id=CYCLE, questions=["q1"], manager_counts={}, assigned={(WHO, "peer"): 4},
                             k=3, summary_questions={"q1": "work"}, **kw).summary_texts

    assert len(texts()[WHO]["work"]) == 3
    assert texts(cancelled={(WHO, "peer"): 1}) == {}  # three given out, three wrote: it would say everybody wrote
    # the small-groups rule changes neither which texts are summarised nor which originals a comparison keeps
    assert texts(small_groups=True) == texts()
    few = build_reports(wrote[:2], cycle_id=CYCLE, questions=["q1"], manager_counts={}, assigned={(WHO, "peer"): 6},
                        k=3, summary_questions={"q1": "work"}, small_groups=True)
    assert few.summary_texts == {}


@db
@pytest.mark.parametrize("answers", [True, False])
def test_on_the_real_path_the_last_form_left_is_never_shown(conns, dbname, monkeypatch, answers):  # noqa: F811
    from fastapi.testclient import TestClient

    admin, web, agg = conns
    admin.execute("UPDATE rule_switch SET is_on = true WHERE code IN ('small_groups', 'form_changes')")
    client, peer = make_app(web, enabled=True), PEERS[0]
    cid = seed_cycle(admin, "TEST changes")
    decided(admin, cid)
    assert client.post(f"/app/admin/cycles/{cid}/launch", data={"test_keys": "1"}, headers=as_(ADMIN)).status_code == 303
    sizes = {"c": cid, "r": peer}
    before = admin.execute(notify_sender.GROUP_SIZES_SQL, sizes).fetchall()
    admin.execute("""INSERT INTO cancelled_form (cycle_id, reviewee, reviewer, role, reason, requested_by, confirmed_by,
                         confirmed_at) SELECT cycle_id, reviewee, reviewer, role, 'other', 'a@x.test', 'b@x.test', now()
                       FROM participant WHERE cycle_id = %s AND reviewee = %s AND role = 'peer' AND reviewer <> %s""",
                  (cid, ANN, peer))
    assert admin.execute(notify_sender.GROUP_SIZES_SQL, sizes).fetchall() == before  # letters and forms: the same size

    app, batcher, pool = relay_for(dbname, monkeypatch)
    with TestClient(app) as rc:
        if answers:
            ctx = dev_fake_fill.load_context(web, cid)
            assert dev_fake_fill.fill_one(web, ctx, MASTER, cid, {"reviewer": peer, "reviewee": ANN, "role": "peer"},
                                          0.0, random.Random(7),
                                          post=lambda body: rc.post("/b/submit", content=body).json()["status"]) == "stored"
        assert client.post(f"/app/admin/cycles/{cid}/close", headers=as_(ADMIN)).status_code == 303
        batcher.flush_cycle(str(cid))
    pool.close()
    aggregate_destroy.reshuffle(agg, str(cid))
    assert client.post(f"/app/unlock/{cid}/open", headers=as_(ADMIN)).status_code == 303
    wid = str(admin.execute("SELECT id FROM unlock_window WHERE cycle_id = %s", (cid,)).fetchone()[0])
    priv, _ = unlock_worker.start(agg, wid, "test-image")
    assert client.post(f"/app/unlock/{cid}/test-keys", headers=as_(ADMIN)).status_code == 303
    assert unlock_worker.poll_once(agg, wid, priv) == "done"
    sealed = web.execute("SELECT payload FROM report WHERE cycle_id = %s AND reviewee = %s", (cid, ANN)).fetchone()
    assert sealed is not None  # there is a report either way
    got = report_seal.for_cycle(web, cid).open(ANN, "payload", sealed["payload"])
    assert got["firm_groups"] is True
    assert got["questions"][0]["groups"]["peer"] == {"shown": False}
