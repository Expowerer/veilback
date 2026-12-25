"""AI themes (jobs/ai_themes.py + the paraphraser's theme pass) without network. The last test walks one TEST cycle on a
throwaway Postgres (VEILBACK_TEST_PG_ADMIN_URL) with the sample provider."""
import json
import random

import pytest

from older_cycle import older_rules
from veilback.core.run_mode import RunModeError
from veilback.jobs import ai_paraphrase as ap
from veilback.jobs import ai_themes as at
from veilback.jobs import aggregate_destroy, unlock_worker
from veilback.web import dev_fake_fill, repo_report
from veilback.web.screens import answer_form
from veilback.web.screens.report import build_view
from veilback.web.screens.report_export import to_csv
from older_cycle import decided
from sealed import opened

from test_surveys_report_export import signed_in
from test_surveys_testkeys import ADMIN_URL, MASTER, conns, db, dbname  # noqa: F401  (module fixtures)
from test_surveys_testkeys_walk import ADMIN, ANN, HR, as_, make_app, relay_for

INPUTS = [f"переказ номер {i}: колега уважно слухає інших і відповідає вчасно" for i in range(6)]


def answer(*themes):
    return json.dumps({"themes": [{"title": t, "summary": s, "count": c} for t, s, c in themes]}, ensure_ascii=False)


def test_a_valid_answer_is_kept_and_small_themes_are_dropped():
    raw = answer(("Увага", "Колегу цінують за уважність.", 4), ("Інше", "Є поодинокі побажання.", 2))
    assert at.parse_themes(raw, INPUTS) == [{"title": "Увага", "summary": "Колегу цінують за уважність.", "count": 4}]
    assert len(at.parse_themes(f"```json\n{raw}\n```", INPUTS)) == 1  # one code fence is tolerated


@pytest.mark.parametrize("raw", [
    "ось теми: " + answer(("А", "Б.", 3)),
    '{"themes": []}',
    '{"themes": [{"title": "А", "summary": "Б.", "count": 3}], "note": "x"}',
    '{"themes": [{"title": "А", "summary": "Б.", "count": 3, "ids": [1, 2, 3]}]}',
    answer(*[("А", "Б.", 1)] * 5),
    answer(("А", "Б.", 7)),
    answer(("А", "Б.", 4), ("В", "Г.", 3)),  # 7 > 6 comments
    answer(("А", "Б.", True)),
    answer(("А", "Б.", "3")),
    answer(("", "Б.", 3)),
    answer(("А" * 81, "Б.", 3)),
    answer(("А", "Б" * 301, 3)),
    answer(("А", "Перше речення. Друге речення.", 3)),
    answer(("А\nБ", "Б.", 3)),
    answer(("А", "Пишіть на http://example.test.", 3)),
    answer(("А", "Загалом: КОЛЕГА уважно слухає інших і відповідає.", 3)),  # 6 words of an input, any case
    answer(("колега уважно слухає", "інших і відповідає вчасно.", 3)),  # split across title and sentence
    answer(("А", "Б.", 3), ("В", "Г.", 0)),
    "x" * 5000,
    "[" * 3000,
])
def test_anything_odd_means_no_themes(raw):
    assert at.parse_themes(raw, INPUTS) == []


class Client:
    def __init__(self, themes=None, fail_theme=False):
        self.themes, self.fail_theme, self.theme_requests = themes, fail_theme, []

    def complete(self, system, text, max_tokens=ap.MAX_OUTPUT_TOKENS):
        if system == ap.STEP1_PROMPT:
            return '{"hide": false, "risky": [], "scale": ["0 1 2 3 4 5 6 7 8 9"], "strength": "нейтральний"}', 10
        if system != at.THEME_PROMPT:
            return "переписано: " + text.split("\n")[-2].replace("СИРЕ", "чисте"), 10
        self.theme_requests.append(text)
        if self.fail_theme:
            raise TimeoutError(f"boom {text}")
        return self.themes or answer(("Тема", "Коротке речення.", 5)), 10


def payload(peers=5, reports=4):
    q = {"question": "q1", "groups": {}, "average": {"shown": False},
         "comments": {"self": ["СИРЕ своє"], "peer": [f"СИРЕ {i}" for i in range(peers)],
                      "report": [f"СИРЕ р{i}" for i in range(reports)]}}
    return {"questions": [q], "total": {"question": "TOTAL", "groups": {}, "average": {"shown": False}, "comments": {}}}


def test_themes_need_five_paraphrases_and_only_paraphrases_are_sent():
    client, pl = Client(), payload()
    ap.Paraphraser(client, themes=True).apply(pl)
    assert pl["questions"][0]["themes"] == {"peer": {"src": "ai", "items": [
        {"title": "Тема", "summary": "Коротке речення.", "count": 5}]}}
    (request,) = client.theme_requests  # peer only: 4 direct reports are below the minimum, self is never paraphrased
    assert request.count("<відгук>") == 5 and "СИРЕ" not in request


def test_a_quote_left_by_the_cap_is_never_sent_for_themes():
    client, pl = Client(), payload(peers=6, reports=0)
    ap.Paraphraser(client, themes=True, max_calls=5).apply(pl)  # 5 paraphrases, 1 quote, no call left
    assert client.theme_requests == [] and "themes" not in pl["questions"][0]
    client, pl = Client(), payload(peers=6, reports=0)
    pp = ap.Paraphraser(client, themes=True, max_calls=99, max_tokens=50)  # the token cap stops at 5 of 6
    pp.apply(pl)
    assert client.theme_requests == [] and pp.stopped == "cap"


@pytest.mark.parametrize("client", [Client(themes="не JSON"), Client(fail_theme=True)])
def test_a_bad_answer_or_an_error_leaves_the_report_without_themes(client, caplog):
    pl = payload()
    ap.Paraphraser(client, themes=True).apply(pl)
    q = pl["questions"][0]
    assert "themes" not in q and len(q["comments"]["peer"]) == 5 and "СИРЕ" not in caplog.text


def test_the_sample_provider_needs_no_key_and_is_refused_outside_test_and_dev():
    env = {at.ENV_AI_PROVIDER: "fake", "SURVEYS_RUN_MODE": "dev"}
    pp = ap.make_paraphraser("key", openrouter_key="key", env=env)  # the sample wins over both keys
    pl = payload(peers=6, reports=0)
    pp.apply(pl)
    q = pl["questions"][0]
    assert q["comment_src"]["peer"] == ["sample"] * 6 and not any("СИРЕ" in t for t in q["comments"]["peer"])
    assert q["themes"]["peer"]["src"] == "sample" and [t["count"] for t in q["themes"]["peer"]["items"]] == [3, 3]
    real = ap.make_paraphraser(None, env=env, real_data=True)  # a real-run cycle gets neither sample text nor themes
    assert real.client is None and not real.themes
    for bad in ({at.ENV_AI_PROVIDER: "fake"}, {at.ENV_AI_PROVIDER: "fake", "SURVEYS_RUN_MODE": "real"}):
        with pytest.raises(RunModeError):
            ap.make_paraphraser(None, env=bad)
    with pytest.raises(ValueError):
        ap.make_paraphraser(None, env={at.ENV_AI_PROVIDER: "other", "SURVEYS_RUN_MODE": "test"})


def test_themes_follow_the_run_mode_with_a_key():
    assert ap.make_paraphraser("key", env={"SURVEYS_RUN_MODE": "test"}).themes
    assert not ap.make_paraphraser("key", env={"SURVEYS_RUN_MODE": "dev"}, real_data=True).themes
    assert not ap.make_paraphraser(None, env={}).themes


def test_the_report_shows_themes_only_with_comments_and_exports_them():
    pl = payload()
    ap.Paraphraser(Client(themes=answer(("=Тема", "Коротке речення.", 5))), themes=True).apply(pl)
    view = build_view(pl, [("q1", "Питання")], include_comments=True)
    peer = next(b for b in view["comments"][0]["blocks"] if b["group"] == "peer")
    assert peer["themes"]["label"] == "Теми сформовано ШІ"
    assert build_view(pl, [("q1", "Питання")], include_comments=False)["comments"] == []
    import datetime
    ctx = {"report": {"reviewee_name": "A", "cycle_name": "C", "released_at": datetime.date(2026, 1, 1)}, "view": view,
           "cal": None, "comments_allowed": True}
    csv_text = to_csv(ctx).decode("utf-8-sig")
    assert "'=Тема. Коротке речення." in csv_text and "Теми сформовано ШІ; коментарів у темі: 5" in csv_text
    hidden = to_csv({**ctx, "view": build_view(pl, [("q1", "Питання")], False), "comments_allowed": False})
    assert "Коротке речення" not in hidden.decode("utf-8-sig")


@db
def test_a_cycle_with_the_sample_provider_publishes_themes(conns, dbname, monkeypatch):  # noqa: F811
    admin, web, agg = conns
    people = [ANN, *(f"t{i}@x.test" for i in range(5))]
    for e in [*people, ADMIN, HR]:
        admin.execute("INSERT INTO directory (work_email, display_name, person_key) VALUES (%s, %s, %s) ON CONFLICT DO NOTHING",
                      (e, e.split("@")[0], "pk-" + e))
    cid = admin.execute("INSERT INTO cycle (name, free_text, ai_paraphrase, closes_at, forms_together) "
                        "VALUES ('TEST themes', true, true, now() + interval '30 days', false) "
                        "RETURNING id").fetchone()[0]
    admin.execute("INSERT INTO cycle_question (cycle_id, position, question_id, has_comment) VALUES (%s, 1, 'q1', true)", (cid,))
    pairs = [(p, "self" if p == ANN else "peer") for p in people]
    for reviewer, role in pairs:
        admin.execute("INSERT INTO participant (cycle_id, reviewee, reviewer, role, approved) VALUES (%s, %s, %s, %s, true)",
                      (cid, ANN, reviewer, role))
    client = make_app(web, enabled=True)
    decided(admin, cid)
    with older_rules(admin):  # themes are made of single comments: a cycle from before the summaries
        assert client.post(f"/app/admin/cycles/{cid}/launch", data={"test_keys": "1"}, headers=as_(ADMIN)).status_code == 303
    monkeypatch.setattr(dev_fake_fill, "COMMENT_CHANCE", 1.0)
    from fastapi.testclient import TestClient
    app, batcher, pool = relay_for(dbname, monkeypatch)
    with TestClient(app) as rc:
        ctx = dev_fake_fill.load_context(web, cid)
        for reviewer, role in pairs:
            answer_form.form_href(cid, role, ANN)
            assert dev_fake_fill.fill_one(web, ctx, MASTER, cid, {"reviewer": reviewer, "reviewee": ANN, "role": role},
                                          0.0, random.Random(len(reviewer)),
                                          post=lambda body: rc.post("/b/submit", content=body).json()["status"]) == "stored"
        assert client.post(f"/app/admin/cycles/{cid}/close", headers=as_(ADMIN)).status_code == 303
        batcher.flush_cycle(str(cid))
    pool.close()
    aggregate_destroy.reshuffle(agg, str(cid))
    assert client.post(f"/app/unlock/{cid}/open", headers=as_(ADMIN)).status_code == 303
    wid = str(admin.execute("SELECT id FROM unlock_window WHERE cycle_id = %s", (cid,)).fetchone()[0])
    priv, _ = unlock_worker.start(agg, wid, "test-image")
    assert client.post(f"/app/unlock/{cid}/test-keys", headers=as_(ADMIN)).status_code == 303
    env = {"SURVEYS_RUN_MODE": "test", at.ENV_AI_PROVIDER: "fake"}
    paraphraser = unlock_worker.paraphraser_from_env(env, real_data=False)
    assert unlock_worker.poll_once(agg, wid, priv, paraphraser=paraphraser) == "done"
    who, stored = admin.execute("SELECT reviewee, payload FROM report WHERE cycle_id = %s", (cid,)).fetchone()
    stored = opened(admin, cid, who, stored)
    assert stored["questions"][0]["themes"]["peer"]["items"][0]["count"] == 5
    # released as usual, the report page view reads the stored themes
    admin.execute("UPDATE cycle SET status = 'closed' WHERE id = %s", (cid,))
    view = build_view(stored, [(q["question_id"], q["text"]) for q in repo_report.get_questions(web, cid)], True)
    assert next(b for b in view["comments"][0]["blocks"] if b["group"] == "peer")["themes"]["items"]


def test_the_page_and_the_print_view_show_themes_to_a_viewer_with_comments_only(monkeypatch):
    def themed(row):
        row["payload"]["questions"][0]["themes"] = {"peer": {"src": "ai", "items": [
            {"title": "Тема-унікальна", "summary": "Коротке речення.", "count": 3}]}}

    client, url, _, _ = signed_in(monkeypatch, "ann@x.test", mutate=themed)
    for path in (url, url + "/print"):
        text = client.get(path).text
        assert "Теми сформовано ШІ" in text and "Тема-унікальна" in text
    client, url, _, _ = signed_in(monkeypatch, "mgr@x.test", view="summary", mutate=themed)
    assert "Тема-унікальна" not in client.get(url).text


def test_dev_run_mode_makes_no_outside_call_even_with_real_keys(monkeypatch, caplog):
    monkeypatch.setattr(ap.urllib.request, "urlopen", lambda *a, **k: pytest.fail("outside call in dev mode"))
    pp = ap.make_paraphraser("key", openrouter_key="key", env={"SURVEYS_RUN_MODE": "dev"})
    assert pp.client is None and pp.stopped == "no_key" and not pp.themes
    assert [r.getMessage() for r in caplog.records if "sample provider" in r.getMessage()] == [
        "ai paraphrase: dev run mode uses only the sample provider, the configured key is not used"]
    payload = {"questions": [{"comments": {"peer": ["один коментар", "другий"]}}], "total": {}}
    pp.apply(payload)
    assert pp.calls == 0 and payload["questions"][0]["comment_src"] == {"peer": ["quote", "quote"]}
