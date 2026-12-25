"""A comment as written is never put into a report of real data: checked on the stored payload after a whole
aggregation run. Needs VEILBACK_TEST_PG_ADMIN_URL."""
import json
import urllib.error
import uuid

import pytest

from older_cycle import older_rules
from sealed import opened
from test_pulse_migrations import ADMIN_URL, admin, as_role, dbname  # noqa: F401  (fresh database per module)
from test_surveys_edit_answer import REVIEWEE, Ballot, _keys, check
from veilback.core.shamir import public_key_fingerprint, split_secret
from veilback.jobs import ai_paraphrase, aggregate_destroy
from veilback.web import relay

needs_db = pytest.mark.skipif(not ADMIN_URL, reason="VEILBACK_TEST_PG_ADMIN_URL not set (needs a scratch Postgres)")
AS_WRITTEN = "слова дослівно так як їх написано"


class Rewriter:
    def complete(self, system, text, max_tokens=None):
        if system == ai_paraphrase.STEP1_PROMPT:
            return '{"hide": false, "risky": [], "scale": [], "strength": "нейтральний"}', 2
        return "переписаний зміст", 5


def closed_cycle(admin, as_role, *, real_run, ai):
    """One self review with a comment, sent through the relay, then the cycle closed and reshuffled."""
    secret, pub = _keys()
    cid = str(admin.execute("INSERT INTO cycle (name, free_text, ai_paraphrase) VALUES ('TEST text', true, %s) "
                            "RETURNING id", (ai,)).fetchone()[0])
    admin.execute("INSERT INTO cycle_question (cycle_id, position, question_id) VALUES (%s, 1, 'q1')", (cid,))
    admin.execute("INSERT INTO participant (cycle_id, reviewee, reviewer, role, approved) VALUES (%s, %s, %s, 'self', true)",
                  (cid, REVIEWEE, REVIEWEE))
    admin.execute("INSERT INTO cycle_key (cycle_id, hpke_public_key, hpke_fingerprint) VALUES (%s, %s, %s)",
                  (cid, pub, public_key_fingerprint(secret)))
    admin.execute("INSERT INTO published_counts (cycle_id) VALUES (%s) ON CONFLICT DO NOTHING", (cid,))
    with older_rules(admin):  # single comments exist only in a cycle from before the summaries
        admin.execute("UPDATE cycle SET status = 'launched' WHERE id = %s", (cid,))
    if real_run:  # the launch checks are not the subject here
        admin.execute("SET session_replication_role = replica")
        admin.execute("UPDATE cycle SET real_run = true WHERE id = %s", (cid,))
        admin.execute("SET session_replication_role = origin")

    class Pool:
        def connection(self):
            return as_role("surveys_submit")

    batcher = relay._pg_batcher(Pool())
    batcher.add(check(Ballot(cid, "self").body(1, 4, hpke=pub, comment=AS_WRITTEN)))
    batcher.flush()
    admin.execute("UPDATE cycle SET status = 'closed' WHERE id = %s", (cid,))
    batcher.flush_cycle(cid)
    with as_role("surveys_aggregate") as agg:
        aggregate_destroy.reshuffle(agg, cid)
    return cid, split_secret(secret)[:2]


def stored_comments(admin, cid):
    envelope = admin.execute("SELECT payload FROM report WHERE cycle_id = %s", (cid,)).fetchone()[0]
    payload = opened(admin, uuid.UUID(cid), REVIEWEE, envelope)
    return json.dumps(payload, ensure_ascii=False), [t for q in payload["questions"] for ts in q["comments"].values()
                                                    for t in ts]


@needs_db
@pytest.mark.parametrize("real_run, test_mode, ai, want", (
    (True, False, False, []),
    (True, True, False, []),  # a real cycle is real data whatever mode the job runs in
    (False, False, False, []),  # no run mode = real data
    (False, False, True, ["переписаний зміст"]),
    (True, False, True, ["переписаний зміст"]),
    (False, True, False, [AS_WRITTEN]),  # test data only
))
def test_only_a_rewritten_comment_of_real_data_is_stored(admin, as_role, dbname, monkeypatch, real_run, test_mode, ai, want):  # noqa: F811
    monkeypatch.setenv("SURVEYS_EXPECTED_DB", dbname)
    for name in ("SURVEYS_RUN_MODE", "SURVEYS_TEST_MODE", "SURVEYS_DEV_TEST_LAUNCH"):
        monkeypatch.delenv(name, raising=False)
    if test_mode:
        monkeypatch.setenv("SURVEYS_TEST_MODE", "1")
    cid, shares = closed_cycle(admin, as_role, real_run=real_run, ai=ai)
    pp = ai_paraphrase.Paraphraser(Rewriter(), drop_on_fallback=not test_mode) if ai else None
    with as_role("surveys_aggregate") as agg:
        aggregate_destroy.run(agg, cid, shares, k=3, paraphraser=pp)
    text, comments = stored_comments(admin, cid)
    assert comments == want
    assert (AS_WRITTEN in text) is (want == [AS_WRITTEN])


class Down:
    def complete(self, system, text, max_tokens=None):
        raise urllib.error.HTTPError("u", 503, "x", {}, None)


@needs_db
@pytest.mark.parametrize("why", ("outage", "cap"))
def test_on_real_data_a_failed_or_capped_rewrite_destroys_nothing(admin, as_role, dbname, monkeypatch, why):  # noqa: F811
    monkeypatch.setenv("SURVEYS_EXPECTED_DB", dbname)
    monkeypatch.setattr(ai_paraphrase, "_sleep", lambda seconds: None)
    cid, shares = closed_cycle(admin, as_role, real_run=True, ai=True)
    pp = (ai_paraphrase.Paraphraser(Down(), drop_on_fallback=True) if why == "outage"
          else ai_paraphrase.Paraphraser(Rewriter(), max_tokens=10, drop_on_fallback=True))

    def left():
        return [admin.execute(f"SELECT count(*) FROM {t} WHERE cycle_id = %s", (cid,)).fetchone()[0]
                for t in ("submission", "report")]
    with as_role("surveys_aggregate") as agg:
        with pytest.raises(aggregate_destroy.AiError):
            aggregate_destroy.run(agg, cid, shares, k=3, paraphraser=pp)
    assert left() == [1, 0]
    with as_role("surveys_aggregate") as agg:  # the opening is repeated once the service is back
        aggregate_destroy.run(agg, cid, shares, k=3, paraphraser=ai_paraphrase.Paraphraser(Rewriter()))
    assert left() == [0, 1] and stored_comments(admin, cid)[1] == ["переписаний зміст"]


@needs_db
def test_on_test_data_an_outage_keeps_going_and_says_so(admin, as_role, dbname, monkeypatch, capsys):  # noqa: F811
    monkeypatch.setenv("SURVEYS_EXPECTED_DB", dbname)
    monkeypatch.setenv("SURVEYS_TEST_MODE", "1")
    monkeypatch.setattr(ai_paraphrase, "_sleep", lambda seconds: None)
    cid, shares = closed_cycle(admin, as_role, real_run=False, ai=True)
    with as_role("surveys_aggregate") as agg:
        aggregate_destroy.run(agg, cid, shares, k=3, paraphraser=ai_paraphrase.Paraphraser(Down()))
    assert stored_comments(admin, cid)[1] == [AS_WRITTEN]
    assert "1 comments kept as written" in capsys.readouterr().err
