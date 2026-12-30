"""0075: a question's own text per role and the open question (comment only). The database tests need
VEILBACK_TEST_PG_ADMIN_URL (as in test_surveys_testkeys.py)."""
from datetime import datetime, timedelta

import psycopg
import pytest
from older_cycle import decided, older_rules
from fastapi.testclient import TestClient

from older_cycle import decided
from veilback.core.aggregate import Answer, aggregate_report
from veilback.core.report_build import report_payload
from veilback.jobs import aggregate_destroy, unlock_worker
from veilback.web import cycle_frame, dev_fake_fill, holders, repo_cycles, repo_heatmap, repo_report, testkeys
from veilback.web.screens import answer_form
from veilback.web.screens.cycle_setup import OPEN_NEEDS_TEXT, apply_action, parse_form, validate
from veilback.web.screens.report import build_view
from veilback.web.screens.report_export import to_csv
from sealed import opened
from test_surveys_report_export import signed_in
from test_surveys_testkeys import ADMIN_URL, MASTER, conns, db, dbname, draft  # noqa: F401  (fixtures)
from test_surveys_testkeys_walk import ADMIN, as_, make_app, relay_for, seed_cycle

ROLES = ("self", "manager", "peer", "report")
EXTRAS = [{"title": "Звʼязок", "note": "Подумайте про пів року", "text_self": "Як ви пояснюєте?",
           "text_manager": "Як пояснює підлеглий?", "text_report": "Як пояснює керівник?"},
          {"scored": False}]


class Form(dict):
    def getlist(self, key):
        value = self.get(key, [])
        return value if isinstance(value, list) else [value]


def test_the_form_fields_of_one_question_and_the_open_one():
    values = parse_form(Form(name="c", q_text=["A?", "Що покращити?"], q_text_self=["Own?", ""], q_title=["", "Т"],
                             q_type=["score", "open"]))
    first, second = values["rows"]
    assert first["text_self"] == "Own?" and "title" not in first and "scored" not in first
    assert second == {"text": "Що покращити?", "has_comment": True, "roles": list(ROLES), "title": "Т", "scored": False}
    assert validate({**values, "closes_raw": ""}) == OPEN_NEEDS_TEXT
    assert validate({**values, "closes_raw": "", "free_text": True}) is None
    orphan = parse_form(Form(name="c", q_text=[""], q_title=["Т"]))
    assert "спільний текст" in validate(orphan)
    assert apply_action([], "add_open")[0]["scored"] is False


def answers(role, qid, scores_comments):
    return [Answer(role, qid, s, c) for s, c in scores_comments]


def test_an_open_question_needs_k_written_comments_and_never_enters_a_figure():
    rows = (answers("peer", "q1", [(4, None), (4, None), (4, None)])
            + answers("peer", "q2", [(5, "один"), (5, "два"), (None, "")])
            + answers("report", "q2", [(1, "а"), (None, "б"), (None, "в")])
            + answers("manager", "q2", [(2, "від керівника")]))
    report = aggregate_report(rows, questions=["q1", "q2"], k=3, manager_count=1, unscored={"q2"})
    open_q = report.questions[1]
    assert not open_q.groups["peer"].shown and "peer" not in open_q.comments  # only 2 wrote
    assert open_q.groups["report"].shown and len(open_q.comments["report"]) == 3
    assert open_q.comments["manager"] == ("від керівника",)
    assert all(c.mean is None for c in open_q.groups.values()) and not open_q.average.shown
    assert report.total.average.mean == 4.0 and not report.total.groups["report"].shown
    payload = report_payload(report)
    assert payload["questions"][1]["open"] is True and "mean" not in payload["questions"][1]["groups"]["report"]

    view = build_view(payload, [("q1", "A?"), ("q2", "O?")], True, meta={"q2": {"scored": False}})
    assert [r["text"] for r in view["rows"]] == ["A?"] and not view["mixed_roles"]
    blocks = {b["group"]: b for b in view["comments"][0]["blocks"]}
    assert view["comments"][0]["open"] and "peer" not in blocks and blocks["report"]["texts"]  # a hidden group: no block
    assert blocks["manager"]["single"] and "self" not in blocks
    assert build_view(payload, [("q2", "O?")], False, meta={"q2": {"scored": False}})["comments"] == []


def save(web, cid, free_text=True):
    return repo_cycles.save_draft(web, cid, "TEST w", "full", True, None, [("Спільне?", False), ("Що змінити?", True)],
                                  free_text=free_text, question_roles=[list(ROLES), list(ROLES)], extras=EXTRAS)


@db
def test_each_role_reads_its_wording_and_the_others_read_the_common_text(conns):  # noqa: F811
    admin, web, _ = conns
    cid = draft(admin)
    assert save(web, cid)
    seen = {role: answer_form.get_questions(web, cid, role)[0]["text"] for role in ROLES}
    assert seen == {"self": "Як ви пояснюєте?", "manager": "Як пояснює підлеглий?", "peer": "Спільне?",
                    "report": "Як пояснює керівник?"}
    first, second = answer_form.get_questions(web, cid, "peer")
    assert (first["title"], first["scored"], second["scored"], second["has_comment"]) == ("Звʼязок", True, False, True)
    assert repo_cycles.save_draft(web, cid, "TEST w", "summary", False, None, [("Plain?", False)])
    row = repo_cycles.list_questions(web, cid)[0]
    assert row["scored"] and all(row[k] is None for k in EXTRAS[0])
    with pytest.raises(psycopg.errors.CheckViolation):
        admin.execute("UPDATE cycle_question SET scored = false WHERE cycle_id = %s", (cid,))  # no comment box


@db
def test_an_open_question_is_not_launched_without_free_text(conns):  # noqa: F811
    admin, web, _ = conns
    cid = seed_cycle(admin, "TEST open refused")
    admin.execute("UPDATE cycle SET free_text = false WHERE id = %s", (cid,))
    admin.execute("UPDATE cycle_question SET has_comment = true, scored = false WHERE cycle_id = %s", (cid,))
    decided(admin, cid)
    with pytest.raises(holders.Refused) as refused:
        testkeys.launch(web, cid, "admin@x.test", MASTER, 2048)
    assert refused.value.message == holders.OPEN_NEEDS_TEXT
    with pytest.raises(psycopg.errors.RaiseException, match="needs free text"):
        admin.execute("UPDATE cycle SET status = 'launched' WHERE id = %s", (cid,))


@db
def test_open_question_end_to_end(conns, dbname, monkeypatch):  # noqa: F811
    admin, web, aggregate = conns
    cid = seed_cycle(admin, "TEST open e2e")
    admin.execute("UPDATE cycle SET free_text = true, hr_sees_comments = true WHERE id = %s", (cid,))
    admin.execute("UPDATE cycle_question SET text = 'Спільне?', text_self = 'Свій текст?', title = 'Коротко' "
                  "WHERE cycle_id = %s", (cid,))
    admin.execute("INSERT INTO cycle_question (cycle_id, position, question_id, text, has_comment, scored) "
                  "VALUES (%s, 9, 'q9', 'Що змінити?', true, false)", (cid,))
    decided(admin, cid)
    with older_rules(admin):  # single comments on open questions: a cycle from before the summaries
        testkeys.launch(web, cid, "admin@x.test", MASTER, 2048)
    app, batcher, pool = relay_for(dbname, monkeypatch)
    with TestClient(app) as rc:
        todo = dev_fake_fill.plan(web, cid, 100)
        post = lambda body: rc.post("/b/submit", content=body).json()["status"]  # noqa: E731
        assert dev_fake_fill.run_fill(web, MASTER, cid, todo, post=post) == {"filled": len(todo), "skipped": 0}
        assert repo_cycles.close_cycle(web, cid)
        batcher.flush_cycle(str(cid))  # what the relay tick does for a closed cycle (G3, G7)
    pool.close()
    assert aggregate_destroy.reshuffle(aggregate, str(cid)) == len(todo)
    client = make_app(web, enabled=True)
    assert client.post(f"/app/unlock/{cid}/open", headers=as_(ADMIN)).status_code == 303
    window = str(admin.execute("SELECT id FROM unlock_window WHERE cycle_id = %s", (cid,)).fetchone()[0])
    private_key, _ = unlock_worker.start(aggregate, window, "test-image")
    assert client.post(f"/app/unlock/{cid}/test-keys", headers=as_(ADMIN)).status_code == 303
    monkeypatch.setenv("SURVEYS_TEST_MODE", "1")  # test data: without AI the sample comments are quoted (never on real data)
    assert unlock_worker.poll_once(aggregate, window, private_key) == "done"

    reviewee, payload = admin.execute("SELECT reviewee, payload FROM report WHERE cycle_id = %s ORDER BY reviewee LIMIT 1",
                                      (cid,)).fetchone()
    payload = opened(admin, cid, reviewee, payload)
    scored = [q for q in payload["questions"] if not q.get("open")]
    open_q = next(q for q in payload["questions"] if q.get("open"))
    assert scored and open_q["question"] == "q9" and open_q["comments"]["self"]
    assert all("mean" not in c for c in open_q["groups"].values()) and not open_q["average"]["shown"]
    form = repo_report.get_questions(web, cid)
    view = build_view(payload, [(q["question_id"], q["text"]) for q in form], True,
                      meta={q["question_id"]: q for q in form})
    assert len(view["rows"]) == len(scored)  # one row per question, all groups in it
    assert view["rows"][0]["title"] == "Коротко" and ("Самооцінка", "Свій текст?") in view["rows"][0]["others"]
    assert [c["text"] for c in view["comments"] if c["open"]] == ["Що змінити?"]
    ctx = {"report": {"reviewee_name": reviewee, "cycle_name": "TEST", "released_at": __import__("datetime").date.today()},
           "view": view, "cal": None, "comments_allowed": True}
    csv = to_csv(ctx).decode("utf-8-sig")
    assert "Коротко: " in csv and "Що змінити?" in csv and '"2. Що змінити?' not in csv
    assert "q9" not in {q["question_id"] for q in repo_heatmap.load(web, cid)[0]}


@db
def test_setup_saves_the_wordings_and_the_form_shows_the_respondents_own(conns, monkeypatch):  # noqa: F811
    admin, web, _ = conns
    # a cycle of the older rules shows its open question without a competency; no draft of today does (the launch rule)
    monkeypatch.setattr(cycle_frame, "unshown_questions", lambda conn, cycle: 0)
    client = make_app(web, enabled=True)
    cid = seed_cycle(admin, "TEST setup wording")
    url = f"/app/admin/cycles/{cid}"
    data = {"name": "TEST setup wording", "roles_form": "1", "q_text": ["Спільне?", "Що змінити?"], "q_title": ["Звʼязок", ""],
            "q_note": ["Подумайте", ""], "q_text_self": ["Свій текст?", ""], "q_text_manager": ["", ""],
            "q_text_report": ["", ""], "q_type": ["score", "open"], "action": "save",
            "closes_at": f"{datetime.now() + timedelta(days=30):%Y-%m-%dT%H:%M}",  # a 360 launch needs a deadline
            **{f"role_{role}": ["0", "1"] for role in ROLES}}
    refused = client.post(url, data=data, headers=as_(ADMIN))
    assert refused.status_code == 400 and OPEN_NEEDS_TEXT in refused.text and 'id="open-needs-text"' in refused.text
    assert client.post(url, data={**data, "free_text": "1"}, headers=as_(ADMIN)).status_code == 303
    page = client.get(url, headers=as_(ADMIN)).text
    assert '>Свій текст?</textarea>' in page and page.count('<option value="open" selected>') == 1
    decided(admin, cid)
    with older_rules(admin):
        assert client.post(f"{url}/launch", data={"test_keys": "1"}, headers=as_(ADMIN)).status_code == 303
    own, peer = (client.get(f"/app/reviews/a/{answer_form.form_href(cid, role, 'ann@x.test').rsplit('/', 1)[1]}",
                            headers=as_(who)).text for who, role in (("ann@x.test", "self"), ("p1@x.test", "peer")))
    assert "Свій текст?" in own and "Спільне?" not in own
    assert "Спільне?" in peer and "Свій текст?" not in peer and "Подумайте" in peer
    assert 'name="s-q1"' in peer and 'name="s-q2"' not in peer and 'name="c-q2"' in peer and "Ваша відповідь" in peer


@db
def test_a_long_question_reads_the_same_in_the_preview_and_the_form_of_each_role(conns, monkeypatch):  # noqa: F811
    admin, web, _ = conns
    monkeypatch.setattr(cycle_frame, "unshown_questions", lambda conn, cycle: 0)
    client = make_app(web, enabled=True)
    cid = seed_cycle(admin, "TEST long question")
    url = f"/app/admin/cycles/{cid}"
    common = ("Колега пояснює свої рішення так, щоб їх можна було перевірити. " * 7).strip()
    wording = {role: f"{role}: {common}"[:480].strip() for role in ("self", "manager", "report")}
    wording["peer"] = common

    def typed(text):  # pasted with line breaks, as a browser sends them
        return text.replace(". ", ".\r\n", 2)

    data = {"name": "TEST long question", "roles_form": "1", "q_text": [typed(common)], "q_title": [""], "q_note": [""],
            **{f"q_text_{role}": [typed(wording[role])] for role in ("self", "manager", "report")},
            "q_type": ["score"], "action": "go:preview",
            "closes_at": f"{datetime.now() + timedelta(days=30):%Y-%m-%dT%H:%M}",
            **{f"role_{role}": ["0"] for role in ROLES}}
    saved = client.post(url, data=data, headers=as_(ADMIN))
    assert saved.status_code == 303 and saved.headers["location"] == f"{url}/preview"
    row = repo_cycles.list_questions(web, cid)[0]
    assert row["text"] == common and row["text_self"] == wording["self"]
    assert f">{common}</textarea>" in client.get(url, headers=as_(ADMIN)).text
    for role in ROLES:
        page = client.get(f"{url}/preview?role={role}", headers=as_(ADMIN)).text
        assert f"1. {wording[role]}</legend>" in page, role
        assert f'href="{url}?step=f"' in page
        assert f'?role={role}" aria-current="page"' in page and page.count('aria-current="page"') >= 1
    decided(admin, cid)
    with older_rules(admin):
        assert client.post(f"{url}/launch", data={"test_keys": "1"}, headers=as_(ADMIN)).status_code == 303
    for who, role in (("ann@x.test", "self"), ("p1@x.test", "peer")):
        href = answer_form.form_href(cid, role, "ann@x.test").rsplit("/", 1)[1]
        assert f"1. {wording[role]}</legend>" in client.get(f"/app/reviews/a/{href}", headers=as_(who)).text, role


def test_the_report_page_and_csv_show_wordings_and_open_answers(monkeypatch):
    def add_open(row):
        row["payload"]["questions"].append({"question": "o1", "open": True, "average": {"shown": False},
                                            "groups": {"self": {"shown": True, "n": 1}, "peer": {"shown": False}},
                                            "comments": {"self": ["своя-відповідь"]}})

    client, url, fake, _ = signed_in(monkeypatch, "ann@x.test", mutate=add_open)
    plain = repo_report.get_questions(None, fake.cid)
    first = {**plain[0], "title": "Коротко", "note": "підказка", "text_manager": "Для керівника?", "scored": True}
    monkeypatch.setattr(repo_report, "get_questions", lambda conn, cid: [
        first, *plain[1:], {"question_id": "o1", "text": "Що змінити?", "scored": False}])
    text = client.get(url).text
    assert "<summary>1. Коротко</summary>" in text and "Як питання бачили інші ролі" in text and "Керівник: Для керівника?" in text
    assert "Відкрите питання" in text and "своя-відповідь" in text and "підказка" in text
    exported = client.get(url + "/export.csv").content.decode("utf-8-sig")
    assert "Коротко: " in exported and "своя-відповідь" in exported
