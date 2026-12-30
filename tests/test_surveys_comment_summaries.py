"""One summary of the written comments per competency: only from three different authors, never an original, a name or a
number of authors, and nothing at all when the AI cannot make a safe one."""
import json
import logging
import time
import urllib.error
import uuid

import psycopg
import pytest

from sealed import opened, sealed
from test_pulse_migrations import ADMIN_URL, admin, as_role, dbname  # noqa: F401  (fresh database per module)
from test_surveys_archive import app_of, browsers
from older_cycle import decided
from test_surveys_assistant import env, mail  # noqa: F401  (env is a fixture)
from test_surveys_edit_answer import REVIEWEE, Ballot, _keys, check
from veilback.core import comment_summary as cs
from veilback.core.report_build import build_reports
from veilback.core.shamir import public_key_fingerprint, split_secret
from veilback.jobs import ai_paraphrase, ai_summary, aggregate_destroy
from veilback.web import comment_summaries, labels, relay

needs_db = pytest.mark.skipif(not ADMIN_URL, reason="VEILBACK_TEST_PG_ADMIN_URL not set (needs a scratch Postgres)")

GOOD = "Пояснює рішення зрозуміло, але про затримки повідомляє запізно."
ORIGINALS = ("Марта Гнатюк вічно зриває строки і мовчить про це до останнього",
             "Добре пояснює, тільки відписує пізно.", "Токсично реагує на будь-які зауваження.")


class Writer:
    """The fake provider: nothing to hide in step 1, then the given text."""

    def __init__(self, out=GOOD):
        self.out, self.sent = out, []

    def complete(self, system, text, max_tokens=None):
        self.sent.append((system, text))
        if system == ai_summary.STEP1_PROMPT:
            return '{"hide": false, "risky": [], "scale": [], "strength": "негативний"}', 1
        assert system == ai_summary.STEP2_PROMPT
        return self.out, 1


class Down:
    def complete(self, system, text, max_tokens=None):
        raise urllib.error.HTTPError("u", 503, "x", {}, None)


# --- who is counted ---------------------------------------------------------------------------------------------------
TEXT = "добре пояснює свої рішення команді"
QUESTIONS = (("q1", "Комунікація", True), ("q2", "Комунікація", False), ("q3", "Планування", True),
             ("q4", "Планування", True), ("q5", "Якість", True), ("q6", None, True), ("q7", None, False),
             ("q8", "Лише відкрите", False))
FIELDS = cs.collected(QUESTIONS)


def _built(authors, *, reissues=None, extra=None, given=None, k=3):
    """`authors` = [(role, {question: text})], one submission each, about one person.
    `given` = (peer forms, direct report forms) given out; None = many."""
    import hashlib
    from veilback.core.answer_schema import target_commit
    cycle = str(uuid.uuid4())
    rows = []
    for i, (role, texts) in enumerate(authors):
        salt = hashlib.sha256(str(i).encode()).digest()
        answers = [{"q": q, "score": 3, **({"comment": texts[q]} if q in texts else {})} for q, _, _ in QUESTIONS]
        doc = {"v": 2, "reviewee": "r@x", "role": role, "salt": __import__("base64").b64encode(salt).decode(),
               "attempt": 0, "answers": answers}
        rows.append((target_commit(cycle, "r@x", role, salt), json.dumps(doc).encode()))
    assigned = {("r@x", role): 9 for role in ("self", "manager", "peer", "report")}
    if given:
        assigned.update({("r@x", "peer"): given[0], ("r@x", "report"): given[1]})
    return build_reports(rows, cycle_id=cycle, questions=[q for q, _, _ in QUESTIONS], manager_counts={"r@x": 1},
                         assigned=assigned, k=k, unscored={q for q, _, s in QUESTIONS if not s},
                         reissues=reissues, summary_questions=FIELDS, summary_extra=extra)


def _texts(built):
    return built.summary_texts.get("r@x", {})


def test_the_questions_whose_text_is_read_need_a_competency_with_a_scale_question():
    assert set(FIELDS) == {"q1", "q2", "q3", "q4", "q5"}


def test_three_different_peers_and_direct_reports_together_are_enough():
    built = _built([("peer", {"q1": TEXT}), ("peer", {"q2": TEXT}), ("report", {"q1": TEXT})])
    assert {k: len(v) for k, v in _texts(built).items()} == {"комунікація": 3}


@pytest.mark.parametrize("authors", [
    # three forms, two authors of text
    [("peer", {"q1": TEXT}), ("peer", {"q1": TEXT}), ("peer", {})],
    # two peers plus the manager and the self review
    [("peer", {"q1": TEXT}), ("peer", {"q1": TEXT}), ("manager", {"q1": TEXT}), ("self", {"q1": TEXT})],
    # three authors about three competencies
    [("peer", {"q1": TEXT}), ("peer", {"q3": TEXT}), ("report", {"q5": TEXT})],
    # one author writes three texts
    [("peer", {"q3": "раз", "q4": TEXT}), ("peer", {"q3": TEXT}), ("peer", {})],
    # nothing but punctuation is no text
    [("peer", {"q1": TEXT}), ("peer", {"q1": TEXT}), ("peer", {"q1": " -- "})],
])
def test_fewer_than_three_authors_give_nothing_to_send(authors):
    assert _texts(_built(authors)) == {}


@pytest.mark.parametrize("third, counts", [
    ({"q1": "добре пояснює свої рішення"}, False),       # four words
    ({"q1": "ок - - - - - так"}, False),                 # signs are not words
    ({"q1": "добре пояснює", "q2": "свої рішення команді"}, False),  # no single text of five words
    ({"q1": "так", "q2": TEXT}, True),
])
def test_an_author_counts_only_with_a_text_of_five_words(third, counts):
    built = _built([("peer", {"q1": TEXT}), ("peer", {"q1": TEXT}), ("report", third)])
    assert bool(_texts(built)) is counts


def test_a_ballot_issued_again_or_a_person_asked_twice_raises_the_number_needed():
    three = [("peer", {"q1": TEXT}), ("peer", {"q1": TEXT}), ("peer", {"q1": TEXT}), ("report", {})]
    assert _texts(_built(three))
    assert _texts(_built(three, reissues={("r@x", "report"): 1})) == {}
    assert _texts(_built(three, extra={"r@x": 1})) == {}


@pytest.mark.parametrize("k, authors, given, summarised", [
    (3, 3, (2, 1), False),  # three forms and a summary would say that all three wrote
    (3, 3, (3, 1), True),
    (3, 3, (4, 0), True),
    (5, 5, (4, 1), False),  # a higher threshold of the cycle: one form more than the authors needed
    (5, 5, (5, 1), True),
])
def test_one_form_more_than_the_authors_needed_must_be_given_out(k, authors, given, summarised):
    peers = min(authors, given[0])
    built = _built([("peer", {"q1": TEXT})] * peers + [("report", {"q1": TEXT})] * (authors - peers), given=given, k=k)
    assert bool(_texts(built)) is summarised


def test_no_comment_and_no_number_of_comments_reaches_the_stored_report():
    """The report of a person is the same whether nobody, one or two wrote, scores being equal."""
    reports = [_built([("peer", {"q1": TEXT, "q2": "слово"} if i < n else {}) for i in range(3)]).reports["r@x"]
               for n in (0, 1, 2, 3)]
    assert all(r == reports[0] for r in reports)
    assert TEXT not in json.dumps(reports[0], ensure_ascii=False)


# --- what the AI may answer -------------------------------------------------------------------------------------------
def _summarise(client, texts=ORIGINALS, names=("Марта Гнатюк", "Оля Коваль")):
    pp = ai_paraphrase.Paraphraser(client)
    payloads = {"r@x": {"questions": []}}
    ai_summary.apply_all(pp, payloads, {"r@x": {"комунікація": list(texts)}}, ai_summary.name_words(names))
    return payloads["r@x"].get("summaries", {}).get("комунікація")


def test_a_safe_summary_is_kept_and_the_authors_go_in_one_request():
    client = Writer()
    assert _summarise(client) == {"text": GOOD, "src": "ai"}
    assert len(client.sent) == 2 and all(text.count("<відгук>") == 3 for _, text in client.sent)


@pytest.mark.parametrize("out", [
    ORIGINALS[1],                                                   # one comment as written
    "Загалом працює рівно. Токсично реагує на будь-які зауваження.",          # a sentence of one comment
    "Відомо, що вічно зриває строки і мовчить.",                     # a run of words of one comment
    "Марта пояснює добре, але пізно відповідає.",                    # a name of the directory, first word
    "Пояснює добре, але Олю часто чекають.",                         # another case form
    "Працює добре разом з Тарасом.",                                 # a name the directory does not have
    "Один колега вважає, що відповіді запізнюються.",                # the opinion of one
    "Дехто зауважує повільні відповіді.",
    "Підлеглі чекають відповідей довше.",                            # who wrote
    "Колеги зазначають повільні відповіді.",
    "Троє людей пишуть про повільні відповіді.",                     # how many
    "Часто каже «потім» замість відповіді.",                         # quotation marks
    "Зриває 3 з кожних 5 строків.",
    "",
    "   ...   ",
])
def test_an_unsafe_summary_is_not_stored(out, monkeypatch):
    monkeypatch.setattr(ai_paraphrase, "_sleep", lambda seconds: None)
    assert _summarise(Writer(out)) is None


@pytest.mark.parametrize("client", [None, Down()])
def test_without_the_service_there_is_no_summary_and_nothing_of_a_comment_is_logged(client, caplog, monkeypatch):
    monkeypatch.setattr(ai_paraphrase, "_sleep", lambda seconds: None)
    with caplog.at_level(logging.DEBUG):
        assert _summarise(client) is None
    assert not any(word in caplog.text for t in ORIGINALS for word in t.split() if len(word) > 4)


class Picky(Writer):
    """Refuses every text with one word; `answer` = what comes instead: an HTTP code, or None for an empty answer."""

    def __init__(self, word, answer):
        super().__init__()
        self.word, self.answer = word, answer

    def complete(self, system, text, max_tokens=None):
        if self.word in text:
            if self.answer is None:
                return "", 0
            raise urllib.error.HTTPError("u", self.answer, "x", {}, None)
        return super().complete(system, text, max_tokens)


@pytest.mark.parametrize("answer", [400, 403, 422, None])
def test_one_text_the_provider_refuses_is_hidden_and_does_not_block_the_opening(answer, monkeypatch):
    monkeypatch.setattr(ai_paraphrase, "_sleep", lambda seconds: None)
    texts = {"r@x": {"комунікація": list(ORIGINALS), "планування": ["Завжди чемний і готовий допомогти"] * 3}}
    pp, payloads = ai_paraphrase.Paraphraser(Picky("Токсично", answer)), {"r@x": {"questions": []}}
    ai_summary.apply_all(pp, payloads, texts, set())
    assert list(payloads["r@x"]["summaries"]) == ["планування"] and pp.stopped is None
    # nothing at all was answered: a wrong right or model, so the opening stops and can be repeated
    pp, payloads = ai_paraphrase.Paraphraser(Picky("<відгук>", answer)), {"r@x": {"questions": []}}
    ai_summary.apply_all(pp, payloads, texts, set())
    assert "summaries" not in payloads["r@x"] and pp.stopped == "error"


@pytest.mark.parametrize("code", [401, 402, 429, 503])
def test_a_fault_of_the_service_stops_the_run_also_when_other_texts_passed(code, monkeypatch):
    monkeypatch.setattr(ai_paraphrase, "_sleep", lambda seconds: None)
    texts = {"r@x": {"комунікація": list(ORIGINALS), "планування": ["Завжди чемний і готовий допомогти"] * 3}}
    pp = ai_paraphrase.Paraphraser(Picky("Токсично", code))
    ai_summary.apply_all(pp, {"r@x": {"questions": []}}, texts, set())
    assert pp.stopped == "error"


def test_the_limits_are_compared_with_every_person_and_competency_and_the_refusal_has_no_number():
    """Whatever enough people wrote or not: a refusal, or its figures, would otherwise tell for how many they did."""
    assigned = {(who, role): 2 for who in ("a@x", "b@x") for role in ("self", "peer", "report")}
    questions = {"q1": "комунікація", "q2": "комунікація", "q3": "планування"}
    for limits in ({"max_calls": 11}, {"max_tokens": 100}):  # 2 people x 2 competencies x 3 calls = 12
        with pytest.raises(aggregate_destroy.AiError) as refused:
            aggregate_destroy.check_summary_caps(ai_paraphrase.Paraphraser(Writer(), **limits), assigned, questions)
        assert not any(c.isdigit() for c in str(refused.value))
    aggregate_destroy.check_summary_caps(ai_paraphrase.Paraphraser(Writer(), max_calls=12), assigned, questions)


@pytest.mark.parametrize("summaries", [0, 1, 7])
def test_the_progress_signal_does_not_count_the_summaries(summaries):
    pp, beats = ai_paraphrase.Paraphraser(Writer()), []
    pp.progress = lambda: beats.append(1)
    texts = {f"{i}@x": {"комунікація": list(ORIGINALS)} for i in range(summaries)}
    ai_summary.apply_all(pp, {who: {} for who in texts}, texts, set())
    assert len(beats) == 1


def test_a_long_run_keeps_giving_the_progress_signal(monkeypatch):
    class Slow(Writer):
        def complete(self, system, text, max_tokens=None):
            time.sleep(0.1)
            return super().complete(system, text, max_tokens)

    monkeypatch.setattr(ai_summary, "BEAT_SECONDS", 0.03, raising=False)
    pp, beats = ai_paraphrase.Paraphraser(Slow()), []
    pp.progress = lambda: beats.append(1)
    ai_summary.apply_all(pp, {"r@x": {}}, {"r@x": {"комунікація": list(ORIGINALS)}}, set())
    assert len(beats) > 2


# --- the form ---------------------------------------------------------------------------------------------------------
def test_fields_stand_only_where_a_text_is_read():
    cycle = {"free_text": True, "owner_rules": True, "ai_paraphrase": True}
    rows = [{"question_id": q, "competency": c, "scored": s, "has_comment": False} for q, c, s in QUESTIONS]
    for role in ("peer", "report"):
        out, on = comment_summaries.form_questions(cycle, role, rows)
        assert on and {q["question_id"] for q in out if q["has_comment"]} == set(FIELDS)
        assert {q["question_id"] for q in out} == set(FIELDS) | {"q6"}
    for role, settings in (("self", cycle), ("manager", cycle), ("manager2", cycle), ("peer", {**cycle, "ai_paraphrase": False})):
        out, _ = comment_summaries.form_questions(settings, role, rows)
        assert not any(q["has_comment"] for q in out) and all(q["scored"] for q in out)
    older = {**cycle, "owner_rules": False, "status": "launched"}
    assert comment_summaries.form_questions(older, "self", rows) == (rows, False)


# --- the job and the database -----------------------------------------------------------------------------------------
def _closed_cycle(admin, as_role, roles, before=None, comments=ORIGINALS):
    """A real launch by the new rules; one ballot per entry of `roles`, the ones after the third without a comment."""
    secret, pub = _keys()
    cid = str(admin.execute("INSERT INTO cycle (name, free_text, ai_paraphrase) VALUES ('TEST summary', true, true) "
                            "RETURNING id").fetchone()[0])
    admin.execute("INSERT INTO cycle_question (cycle_id, position, question_id, has_comment, competency) "
                  "VALUES (%s, 1, 'q1', true, 'Комунікація')", (cid,))
    people = [(REVIEWEE, "self")] + [(f"p{i}@x", role) for i, role in enumerate(roles)]
    for reviewer, role in people:
        admin.execute("INSERT INTO participant (cycle_id, reviewee, reviewer, role, approved) VALUES (%s, %s, %s, %s, true)",
                      (cid, REVIEWEE, reviewer, role))
    admin.execute("INSERT INTO cycle_key (cycle_id, hpke_public_key, hpke_fingerprint) VALUES (%s, %s, %s)",
                  (cid, pub, public_key_fingerprint(secret)))
    admin.execute("INSERT INTO published_counts (cycle_id) VALUES (%s) ON CONFLICT DO NOTHING", (cid,))
    if before:
        before(cid)
    admin.execute("UPDATE cycle SET status = 'launched' WHERE id = %s", (cid,))

    class Pool:
        def connection(self):
            return as_role("surveys_submit")

    batcher = relay._pg_batcher(Pool())
    for i, role in enumerate(roles):
        batcher.add(check(Ballot(cid, role).body(1, 4, hpke=pub, comment=comments[i] if i < len(comments) else None)))
        batcher.flush()
    admin.execute("UPDATE cycle SET status = 'closed' WHERE id = %s", (cid,))
    batcher.flush_cycle(cid)
    with as_role("surveys_aggregate") as agg:
        aggregate_destroy.reshuffle(agg, cid)
    return cid, split_secret(secret)[:2]


def _stored(admin, cid):
    envelope = admin.execute("SELECT payload FROM report WHERE cycle_id = %s", (cid,)).fetchone()[0]
    return opened(admin, uuid.UUID(cid), REVIEWEE, envelope)


@needs_db
@pytest.mark.parametrize("roles, client, want", [
    (("peer", "peer", "report", "peer"), Writer(), GOOD),
    (("peer", "peer", "report"), Writer(), None),  # three forms given out
    (("peer", "peer"), Writer(), None),
    (("peer", "peer", "report", "peer"), Writer(ORIGINALS[2]), None),
])
def test_the_job_stores_a_summary_or_nothing_and_destroys_the_originals(admin, as_role, dbname, monkeypatch,  # noqa: F811
                                                                        roles, client, want):
    monkeypatch.setenv("SURVEYS_EXPECTED_DB", dbname)
    monkeypatch.setattr(ai_paraphrase, "_sleep", lambda seconds: None)
    cid, shares = _closed_cycle(admin, as_role, roles)
    with as_role("surveys_aggregate") as agg:
        aggregate_destroy.run(agg, cid, shares, k=3, paraphraser=ai_paraphrase.Paraphraser(client, drop_on_fallback=True))
    payload = _stored(admin, cid)
    assert payload.get("summaries", {}).get("комунікація", {}).get("text") == want
    text = json.dumps(payload, ensure_ascii=False)
    assert not any(original in text for original in ORIGINALS)
    assert all(not q["comments"] for q in payload["questions"]) and "comment_src" not in text
    assert admin.execute("SELECT count(*) FROM submission WHERE cycle_id = %s", (cid,)).fetchone()[0] == 0
    if len(roles) < 4:
        assert client.sent == []


def _left(admin, cid):
    return tuple(admin.execute(f"SELECT count(*) FROM {table} WHERE cycle_id = %s", (cid,)).fetchone()[0]
                 for table in ("submission", "wrapped_share", "spent_token", "report"))


@needs_db
@pytest.mark.parametrize("real", [True, False])
@pytest.mark.parametrize("fault, message", [
    ({"client": Down()}, "AI_FAILED_MESSAGE"),
    ({"client": Writer(), "max_tokens": 10 ** 6, "spent": True}, "AI_LIMIT_MESSAGE"),
])
def test_an_outage_stops_the_opening_and_it_can_be_repeated(admin, as_role, dbname, monkeypatch, real,  # noqa: F811
                                                           fault, message):
    monkeypatch.setenv("SURVEYS_EXPECTED_DB", dbname)
    monkeypatch.setattr(ai_paraphrase, "_sleep", lambda seconds: None)
    cid, shares = _closed_cycle(admin, as_role, ("peer", "peer", "report", "peer"))
    before = _left(admin, cid)
    pp = ai_paraphrase.Paraphraser(fault["client"], max_tokens=fault.get("max_tokens", 10 ** 9), drop_on_fallback=real)
    if fault.get("spent"):
        pp.tokens = pp.max_tokens  # used up during the run, after the check before the first call
    with as_role("surveys_aggregate") as agg, pytest.raises(aggregate_destroy.AiError) as refused:
        aggregate_destroy.run(agg, cid, shares, k=3, paraphraser=pp)
    assert str(refused.value) == getattr(aggregate_destroy, message)
    assert labels.RESULTS[str(refused.value)]
    assert _left(admin, cid) == before and before[0] == 4 and before[3] == 0
    assert admin.execute("SELECT status FROM cycle WHERE id = %s", (cid,)).fetchone()[0] == "closed"
    with as_role("surveys_aggregate") as agg:  # the repeat, with the service back
        aggregate_destroy.run(agg, cid, shares, k=3, paraphraser=ai_paraphrase.Paraphraser(Writer(), drop_on_fallback=real))
    assert _stored(admin, cid)["summaries"]["комунікація"]["text"] == GOOD
    assert _left(admin, cid)[0] == 0


@needs_db
def test_nobody_of_the_portal_changes_a_summary_or_who_reads_it_after_launch(admin, as_role):  # noqa: F811
    cid = admin.execute("INSERT INTO cycle (name) VALUES ('TEST fixed') RETURNING id").fetchone()[0]
    with as_role("surveys_web") as web:
        comment_summaries.save_draft(web, cid, True)
        assert not web.execute("SELECT has_column_privilege('report', 'payload', 'UPDATE')").fetchone()[0]
    admin.execute("UPDATE cycle SET status = 'launched' WHERE id = %s", (cid,))
    with pytest.raises(psycopg.errors.RaiseException):
        admin.execute("UPDATE cycle SET summaries_for_hr = false WHERE id = %s", (cid,))


# --- who reads it -----------------------------------------------------------------------------------------------------
def _report(env, *, for_hr, summary=True, protected=False, mgr_reads=True):
    """A published report of Ann in a cycle with summaries; returns its path."""
    cid = env.db.execute(
        "INSERT INTO cycle (name, status, report_access_level, manager_report_view, hr_sees_comments, free_text, "
        "ai_paraphrase, summaries_for_hr) VALUES ('TEST summary', 'draft', 'full', 'summary', false, true, true, %s) "
        "RETURNING id", (for_hr,)).fetchone()["id"]
    env.db.execute("INSERT INTO cycle_question (cycle_id, question_id, position, text, has_comment, scored, competency) "
                   "VALUES (%s, 'q1', 1, 'Question one', true, true, 'Комунікація')", (cid,))
    for reviewer, role in (("ann", "self"), ("mgr", "manager")):
        env.db.execute("INSERT INTO participant (cycle_id, reviewer, reviewee, role, approved) VALUES (%s, %s, %s, %s, true)",
                       (cid, mail(reviewer), mail("ann"), role))
    # who sees the report: the manager when chosen, the HR person "hr" on the list
    decided(env.db, cid)
    env.db.execute("UPDATE manager_recipient_choice SET open_first = %s WHERE cycle_id = %s", (mgr_reads, cid))
    env.db.execute("INSERT INTO cycle_hr_viewer (cycle_id, person_key) VALUES (%s, 'k-hr')", (cid,))
    if protected:
        env.db.execute("INSERT INTO cycle_protected_person (cycle_id, person_key) VALUES (%s, 'k-ann')", (cid,))
    env.db.execute("UPDATE cycle SET status = 'launched', launched_at = now() WHERE id = %s", (cid,))
    env.db.execute("UPDATE cycle SET status = 'closed' WHERE id = %s", (cid,))
    cell = {"shown": True, "mean": 4.0, "n": 3}
    block = {"question": "q1", "groups": {"peer": cell}, "average": cell, "comments": {}}
    payload = {"questions": [block], "total": block,
               **({"summaries": {"комунікація": {"text": GOOD, "src": "ai"}}} if summary else {})}
    env.db.execute("INSERT INTO report (cycle_id, reviewee, payload, department) VALUES (%s, %s, %s, 'Dev')",
                   (cid, mail("ann"), sealed(env.db, cid, mail("ann"), payload)))
    env.db.execute("UPDATE report SET checked_at = now(), checked_by = %s WHERE cycle_id = %s", (mail("hr"), cid))
    env.db.execute("UPDATE report SET released_at = now() WHERE cycle_id = %s", (cid,))
    return f"/app/reports/{cid}/{mail('ann')}"


@needs_db
@pytest.mark.parametrize("for_hr", [False, True])
def test_the_person_and_the_recipient_read_one_text_and_hr_only_by_permission(env, for_hr):  # noqa: F811
    path = _report(env, for_hr=for_hr)
    pages = browsers(app_of(env), "ann", "mgr", "hr")
    for who in ("ann", "mgr"):
        page = pages[who].get(path).text
        assert GOOD in page and 'id="feedback"' not in page
    assert (GOOD in pages["hr"].get(path).text) is for_hr
    for file in ("/print", "/export.csv"):  # no file carries a summary, HR's or anybody's
        for who in ("ann", "hr"):
            assert GOOD not in pages[who].get(path + file).text


@needs_db
def test_hr_of_the_list_reads_the_summary_beside_the_totals_and_nobody_else_of_hr_does(env):  # noqa: F811
    env.db.execute("INSERT INTO directory_grant (email, scope, person_key) VALUES (%s, 'surveys_hr', 'k-boss')", (mail("boss"),))
    path = _report(env, for_hr=True)
    pages = browsers(app_of(env), "hr", "boss")
    page = pages["hr"].get(path).text
    assert 'id="hr-scores"' in page and GOOD in page
    assert pages["boss"].get(path).status_code == 403


@needs_db
def test_a_protected_report_gives_no_summary_to_hr_nor_to_a_manager_who_was_not_chosen(env):  # noqa: F811
    path = _report(env, for_hr=True, protected=True, mgr_reads=False)
    pages = browsers(app_of(env), "hr", "mgr", "ann")
    for who in ("hr", "mgr"):
        answer = pages[who].get(path)
        assert answer.status_code == 403 and GOOD not in answer.text, who
    assert GOOD in pages["ann"].get(path).text


@needs_db
def test_without_a_summary_the_page_says_one_neutral_line(env):  # noqa: F811
    path = _report(env, for_hr=False, summary=False)
    page = browsers(app_of(env), "ann")["ann"].get(path).text
    assert comment_summaries.NONE_LINE in page and 'class="competency-summary"' in page
    assert page.index('class="competency-summary"') > page.index('id="hidden-why"')  # after the comparison, not in it


def test_an_open_question_nobody_will_see_is_warned_about_at_the_question():  # 5.1
    cycle = {"free_text": True, "ai_paraphrase": True, "status": "draft"}
    everybody = ["self", "manager", "peer", "report"]
    rows = [{"scored": True, "competency": "Teamwork", "roles": ["peer", "report"]},
            {"scored": False, "competency": "Teamwork", "roles": ["peer"]},          # read: no warning
            {"scored": False, "competency": "", "roles": everybody},                 # no competency
            {"scored": False, "competency": "Teamwork", "roles": ["self"]},          # nobody who writes
            {"scored": False, "competency": "Teamwork", "roles": everybody}]         # only some of those asked
    found = comment_summaries.dropped(cycle, rows)
    assert sorted(found) == [2, 3, 4]
    assert "жодну форму" in found[2] and "жодну форму" in found[3] and "не всі" in found[4]
    assert sorted(comment_summaries.dropped({**cycle, "free_text": False}, rows)) == [1, 2, 3, 4]
    assert comment_summaries.dropped({**cycle, "status": "launched", "owner_rules": False}, rows) == {}
