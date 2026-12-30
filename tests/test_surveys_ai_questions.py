"""AI drafts of questions (migration 0108). A fake client only: no outside call. The database test needs
VEILBACK_TEST_PG_ADMIN_URL."""
import json

import pytest

from veilback.core.question_suggest import parse_answer, request_text
from veilback.web import ai_questions
from test_surveys_setup015 import client_on_db, draft  # noqa: F401  (fixture)
from test_surveys_testkeys import conns, db, dbname  # noqa: F401  (fixtures)


class Fake:
    def __init__(self, answer):
        self.answer, self.sent = answer, []

    def complete(self, system, text, max_tokens):
        self.sent.append(text)
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer, 1


GOOD = json.dumps({"questions": [{"text": "Пояснює  рішення зрозуміло.", "competency": "комунікація"},
                                 {"text": "Тримає домовленості.", "competency": "Чуже"}, {"text": 5}]})


def test_only_role_competencies_and_language_leave_and_only_clean_questions_come_back():
    sent = json.loads(request_text(" Аналітик \n даних ", ["Комунікація", "", "a", "b", "c", "d", "e"], "uk"))
    assert sent == {"role": "Аналітик даних", "competencies": ["Комунікація", "a", "b", "c", "d"], "language": "Ukrainian"}
    assert parse_answer(f"```json\n{GOOD}\n```", ["Комунікація"], 500) == [
        {"text": "Пояснює рішення зрозуміло.", "competency": "Комунікація"},
        {"text": "Тримає домовленості.", "competency": None}]
    for bad in ("no json", "{", '{"questions": "x"}', '{"questions": []}', '{"questions": [{"text": "a\\u0000b"}]}',
                '{"questions": [{"text": "a\\ud800"}]}'):
        with pytest.raises(ValueError):
            parse_answer(bad, [], 500)


def test_the_switch_is_off_by_default_and_the_sample_provider_makes_no_call():
    assert not ai_questions.enabled({}) and ai_questions.enabled({"SURVEYS_AI_QUESTIONS": "1"})
    assert ai_questions.make_client({"SURVEYS_RUN_MODE": "real"}) is None  # no key
    keyed = {"SURVEYS_ANTHROPIC_API_KEY": "k"}
    assert ai_questions.make_client({**keyed, "SURVEYS_RUN_MODE": "real"}) is not None  # nothing personal goes out
    assert ai_questions.make_client({**keyed, "SURVEYS_RUN_MODE": "dev"}) is None  # as for the paraphrase
    env = {"SURVEYS_RUN_MODE": "test", "SURVEYS_AI_PROVIDER": "fake", "SURVEYS_OPENROUTER_API_KEY": "k"}
    assert isinstance(ai_questions.make_client(env), ai_questions._SampleClient)


@db
def test_proposals_are_unsaved_failures_keep_the_typed_rows_and_the_day_has_a_limit(conns, client_on_db, monkeypatch):  # noqa: F811
    admin = conns[0]
    cid = draft(admin, "TEST ai questions")
    url = f"/app/admin/cycles/{cid}"
    client = client_on_db("ann@x.test", {"surveys_admin"})
    assert 'id="ai-questions"' not in client.get(url).text
    csrf = client.get(url).text.split('name="csrf" value="', 1)[1].split('"', 1)[0]
    data = {"csrf": csrf, "name": "TEST ai questions", "action": "suggest", "q_text": "Мій рядок",
            "ai_role": "Аналітик", "ai_comp": "Комунікація"}
    assert client.post(url, data=data).status_code == 403  # switched off
    monkeypatch.setenv("SURVEYS_AI_QUESTIONS", "1")
    fake = Fake(GOOD)
    monkeypatch.setattr(ai_questions, "make_client", lambda env=None: fake)
    page = client.post(url, data=data)
    assert page.status_code == 200 and "Мій рядок" in page.text and "Пояснює рішення зрозуміло." in page.text
    assert "TEST ai questions" not in fake.sent[0] and "Мій рядок" not in fake.sent[0]
    assert admin.execute("SELECT count(*) FROM cycle_question WHERE cycle_id = %s", (cid,)).fetchone()[0] == 0
    for answer in (OSError("down"), "not json"):
        fake.answer = answer
        failed = client.post(url, data=data)
        assert failed.status_code == 200 and 'id="ai-note"' in failed.text and "Мій рядок" in failed.text
    admin.execute("UPDATE ai_question_day SET used = %s", (ai_questions.DAILY_LIMIT - 2,))
    fake.answer = GOOD
    assert "Пояснює рішення" in client.post(url, data=data).text
    same = client.post(url, data={**data, "q_text": ["Пояснює рішення зрозуміло.", "Тримає домовленості."]})
    assert 'id="ai-note"' in same.text and same.text.count('>Тримає домовленості.</textarea>') == 1  # nothing added twice
    over = client.post(url, data=data)
    assert 'id="ai-note"' in over.text and "Пояснює рішення" not in over.text and len(fake.sent) == 5
    assert admin.execute("SELECT used FROM ai_question_day").fetchone()[0] == ai_questions.DAILY_LIMIT
