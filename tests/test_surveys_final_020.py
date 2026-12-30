"""The last fixes of 0.1.20: a guest can sign out, the home page and the form say that the deadline has passed, «hidden»
is explained only where something is hidden, and one rule decides which open question a form shows."""
import datetime as dt
import uuid

import pytest

from veilback.core import notify
from veilback.web import comment_summaries, cycle_frame
from veilback.web.screens.report import build_view
from test_surveys_archive import app_of, browsers, needs_db
from test_surveys_assistant import env, mail  # noqa: F401  (fixtures)
from test_surveys_guest import app_for, client_of, guest_session, with_session
from test_surveys_report import QUESTIONS, cell, payload

HTML = {"accept": "text/html"}


@pytest.mark.parametrize("path", ["/app/", "/app/login"])
def test_a_guest_refused_elsewhere_is_offered_to_sign_out_and_can(path):  # 7.2
    client = with_session(client_of(app_for("test"), https=False), guest_session())
    refused = client.get(path, headers=HTML)
    assert refused.status_code == 403
    assert 'action="/app/guest/logout"' in refused.text and 'value="t"' in refused.text
    out = client.post("/app/guest/logout", data={"csrf": "t"})
    assert out.status_code == 200 and 'href="/app/"' in out.text
    assert "guest" not in client.get("/app/test-mode.css").headers.get("set-cookie", "")


@needs_db
def test_after_the_deadline_neither_the_home_page_nor_the_form_asks_to_answer(env):  # noqa: F811  (7.1, 7.3)
    env.new_rules = True
    cid = env.cycle("launched")
    env.db.execute("ALTER TABLE participant DISABLE TRIGGER USER")  # with no peer list the launch holds every form
    env.db.execute("UPDATE participant SET approved = true WHERE cycle_id = %s", (cid,))
    env.db.execute("ALTER TABLE participant ENABLE TRIGGER USER")
    mgr = browsers(app_of(env), "mgr")["mgr"]

    def closes(offset):
        env.db.execute("ALTER TABLE cycle DISABLE TRIGGER USER")  # the deadline is moved by its own screen
        env.db.execute("UPDATE cycle SET closes_at = now() + %s WHERE id = %s", (offset, cid))
        env.db.execute("ALTER TABLE cycle ENABLE TRIGGER USER")

    closes(dt.timedelta(days=2))
    home = mgr.get("/app/").text
    assert "data-deadline-past" not in home and 'aria-label="Заповнити:' in home
    link = home.split('<a class="btn sm primary" href="')[1].split('"')[0].split("#")[0].replace("&amp;", "&")
    form = mgr.get(link).text
    assert "Після цього надіслати відповідь буде неможливо" in form and 'id="guest-out"' not in form
    closes(dt.timedelta(hours=-1))
    home = mgr.get("/app/").text
    assert "data-deadline-past" in home and 'aria-label="Заповнити:' not in home


def test_hidden_is_explained_only_when_a_figure_is_hidden():
    assert build_view(payload(), QUESTIONS, True).get("any_hidden")
    shown = payload()
    for q in [*shown["questions"], shown["total"]]:
        q["groups"]["report"] = cell(4.0, 3)
    assert "any_hidden" not in build_view(shown, QUESTIONS, True)


def test_the_launch_blocker_counts_the_open_questions_the_editor_warns_about(monkeypatch):
    cycle = {"id": uuid.uuid4(), "free_text": True, "ai_paraphrase": True, "status": "draft"}
    rows = [{"scored": True, "competency": "Teamwork", "roles": ["peer"]},
            {"scored": False, "competency": "Teamwork", "roles": ["peer"]},
            {"scored": False, "competency": "", "roles": ["peer", "self"]},
            {"scored": False, "competency": "Teamwork", "roles": ["self"]}]
    monkeypatch.setattr(cycle_frame.repo_cycles, "list_questions", lambda conn, cid: rows)
    monkeypatch.setattr(cycle_frame.repo_rules, "summaries_on", lambda conn, cid: False)
    assert cycle_frame.unshown_questions(None, cycle) == 2 == len(comment_summaries.dropped(cycle, rows))
    assert cycle_frame.unshown_questions(None, {**cycle, "free_text": False}) == 3


def test_the_launch_letter_names_the_deadline():  # 7.4
    when = dt.datetime(2027, 3, 1, 15, 0, tzinfo=dt.timezone.utc)
    for lang, line in (("uk", "Дедлайн: 01.03.2027 17:00"), ("en", "Deadline: 01.03.2027 17:00")):
        assert line in notify.render(notify.LAUNCHED, "C", "L", lang=lang, deadline=when)[1]
