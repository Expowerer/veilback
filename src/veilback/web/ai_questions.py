"""«Suggest questions» in a draft cycle: the switch, the daily limit and the one call to the outside AI.

Off unless SURVEYS_AI_QUESTIONS=1. The client is the one of jobs/ai_paraphrase.py, with its keys, model, routing and
zero-retention settings. Only what core/question_suggest.py builds leaves: role name, competency names, language; never
people, answers, reports or the company's name. Nothing is stored here; a failure is a plain message and its type in the
log, never the text of an answer."""
from __future__ import annotations

import json
import logging
import os

from veilback.core import question_suggest as core
from veilback.core.run_mode import DEV, RunModeError, run_mode
from veilback.i18n import lang, tr
from veilback.jobs import ai_paraphrase, ai_themes

log = logging.getLogger("surveys.ai_questions")

ENV_SWITCH = "SURVEYS_AI_QUESTIONS"  # "1" = on
ENV_AI_KEY = "SURVEYS_ANTHROPIC_API_KEY"
ENV_OPENROUTER_KEY = "SURVEYS_OPENROUTER_API_KEY"
ENV_OPENROUTER_MODEL = "SURVEYS_OPENROUTER_MODEL"
DAILY_LIMIT = 20  # requests of the whole deployment (migration 0108)
TIMEOUT_SECONDS = 40  # longer than one comment's: a whole list is written

NEED_ROLE = "Впишіть назву ролі."
UNAVAILABLE = "Сервіс ШІ не відповів. Спробуйте пізніше; ваші питання на місці."
NOT_SET = "Сервіс ШІ не налаштовано на цьому сервері."
BAD_ANSWER = "ШІ відповів не так, як треба. Спробуйте ще раз; ваші питання на місці."
LIMIT = "Ліміт запитів на сьогодні вичерпано ({n}). Спробуйте завтра."
NO_ROOM = "Досягнуто максимум питань: спершу видаліть зайві."
NOTHING_NEW = "Нових питань немає: усі запропоновані вже є в переліку."


class Refused(Exception):
    """The message is a plain text for the page."""


def enabled(env=None) -> bool:
    return (os.environ if env is None else env).get(ENV_SWITCH) == "1"


class _SampleClient:
    """SURVEYS_AI_PROVIDER=fake (test / dev only): sample questions, no outside call."""

    def complete(self, system: str, text: str, max_tokens: int = 0):
        asked = json.loads(text)
        about = asked["competencies"] or [asked["role"]]
        return json.dumps({"questions": [{"text": tr("Зразок (не ШІ): як людина проявляє «{name}»?", name=name),
                                          "competency": name} for name in about]}, ensure_ascii=False), 0


def make_client(env=None):
    """None = no key to use. As for the paraphrase: the sample provider wins over every key, and dev mode makes no
    outside call without SURVEYS_AI_PROVIDER=openrouter. Real mode is allowed: no personal data goes out."""
    env = os.environ if env is None else env
    if ai_themes.fake_selected(env):
        return _SampleClient()
    key = env.get(ENV_AI_KEY)
    if ai_themes.openrouter_selected(env):
        key = None
    elif run_mode(env) == DEV:
        return None
    return ai_paraphrase.build_client(key, env.get(ENV_OPENROUTER_KEY), env.get(ENV_OPENROUTER_MODEL), env,
                                      timeout=TIMEOUT_SECONDS)


def take_slot(conn) -> bool:
    """Counts one request of today (Kyiv); False = the limit is reached and nothing was counted."""
    with conn.transaction():
        return conn.execute(
            """INSERT INTO ai_question_day AS a (day, used) VALUES ((now() AT TIME ZONE 'Europe/Kyiv')::date, 1)
               ON CONFLICT (day) DO UPDATE SET used = a.used + 1 WHERE a.used < %s RETURNING used""",
            (DAILY_LIMIT,)).fetchone() is not None


def suggest(conn, role: str, competencies, max_text: int) -> list[dict]:
    """Proposals [{"text", "competency"}], or Refused. A request that left counts, whatever came back."""
    if not core.clean(role):
        raise Refused(tr(NEED_ROLE))
    try:
        client = make_client()
    except (ValueError, RunModeError):  # a wrong routing, provider or run mode setting
        client = None
    if client is None:
        raise Refused(tr(NOT_SET))
    if not take_slot(conn):
        raise Refused(tr(LIMIT, n=DAILY_LIMIT))
    try:
        answer, _ = client.complete(core.SYSTEM, core.request_text(role, competencies, lang()), core.MAX_TOKENS)
    except Exception as exc:  # network, HTTP error or an error body: all the same to the person
        log.warning("ai questions: request failed (%s)", type(exc).__name__)
        raise Refused(tr(UNAVAILABLE)) from None
    try:
        return core.parse_answer(str(answer), competencies, max_text)
    except (ValueError, RecursionError):  # the latter: JSON nested absurdly deep
        log.warning("ai questions: unusable answer")
        raise Refused(tr(BAD_ANSWER)) from None
