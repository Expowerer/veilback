"""Step «Форми» as one flow (0.1.6): every rule through the HTTP route with the fake repo, no JavaScript. The adds from a
previous cycle and from a pasted list run over a real Postgres."""
import re

import pytest
from fastapi import Request

from veilback.web import repo_cycles
from veilback.web.screens import cycle_copy
from veilback.web.screens.cycle_setup import MAX_QUESTIONS
from test_surveys_cycle_setup import FakeCycles, client, msal, sign_in  # noqa: F401
from test_surveys_testkeys import conns, db, dbname  # noqa: F401  (fixtures)
from test_surveys_testkeys_walk import ADMIN, as_, make_app, seed_cycle


class Cycles(FakeCycles):
    """The fake keeps the whole row, so «stored» can be compared with «shown»."""
    stored = None

    def save_draft(self, conn, cid, *args, extras=None):
        ok = super().save_draft(conn, cid, *args)
        self.stored = extras
        return ok

    def list_questions(self, conn, cid):
        rows = super().list_questions(conn, cid)
        return [{**row, **e} for row, e in zip(rows, self.stored)] if self.stored else rows


@pytest.fixture
def cycles():
    return Cycles()


@pytest.fixture
def step(client, msal, cycles):  # noqa: F811
    cid = cycles.add("c1")
    token = sign_in(client, msal)
    url = f"/app/admin/cycles/{cid}"

    def post(action, texts=(), types=None, **more):
        types = types or ["score"] * len(texts)
        return client.post(url, data={"csrf": token, "name": "c1", "q_text": list(texts), "q_type": types,
                                      "action": action, **more})
    return post, cid, url, cycles


def pane(page: str, name: str) -> bool:
    """Is this step the one the page opened on?"""
    return re.search(rf'data-pane="{name}"[^>]*class="on"', page) is not None


def rows(page: str) -> list[str]:
    return re.findall(r'<textarea class="q-long" name="q_text"[^>]*>[^<]*', page)


def test_add_offers_three_types_stays_on_the_step_and_puts_the_cursor_in_the_new_question(step):
    post, cid, url, cycles = step
    first = post("add:score")
    assert all(f'value="add:{k}"' in first.text for k in ("score", "comment", "open"))
    assert all(x in first.text for x in ("+ Додати питання", "Оцінка 1–5 з коментарем", "Відкрите питання",
                                         "Додати з попереднього циклу", "Вставити списком"))
    for kind in ("score", "comment", "open"):
        page = post(f"add:{kind}", ["A?"]).text
        assert pane(page, "f") and "autofocus" in rows(page)[1] and "autofocus" not in rows(page)[0]
        assert page.count(f'<option value="{kind}" selected>') == (2 if kind == "score" else 1)
    assert cycles.questions[cid] == []  # adding saves nothing


def test_the_type_of_a_row_changes_and_what_is_stored_equals_what_was_shown(step):
    post, cid, url, cycles = step
    assert post("save", ["A?", "B?", "C?"], ["open", "comment", "score"], free_text="1").status_code == 303
    assert cycles.questions[cid] == [("A?", True), ("B?", True), ("C?", False)]
    assert [r.get("scored", True) for r in cycles.stored] == [False, True, True]
    assert post("save", ["A?", "B?", "C?"], ["score", "score", "comment"], free_text="1").status_code == 303
    assert cycles.questions[cid] == [("A?", False), ("B?", False), ("C?", True)]


def test_an_empty_question_is_an_error_in_its_row_and_the_step_opens_there(step):
    post, cid, url, cycles = step
    r = post("next:s", ["A?", "  "])
    assert r.status_code == 400 and pane(r.text, "f") and not pane(r.text, "s")
    assert r.text.count("Порожнє питання") == 1 and r.text.count('aria-invalid="true"') == 1
    assert len(rows(r.text)) == 2 and cycles.questions[cid] == []


def test_too_many_questions_are_refused_and_at_the_maximum_the_button_says_why(step):
    post, cid, url, cycles = step
    many = [f"Q{i}?" for i in range(MAX_QUESTIONS + 1)]
    r = post("save", many)
    assert r.status_code == 400 and len(rows(r.text)) == MAX_QUESTIONS + 1 and cycles.questions[cid] == []
    full = post("add:score", many[:MAX_QUESTIONS]).text
    assert len(rows(full)) == MAX_QUESTIONS and 'id="questions-full"' in full and 'value="add:score"' not in full
    assert re.search(r'disabled>\+ Додати питання', full)


@pytest.mark.parametrize("kind", ["comment", "open"])
def test_free_text_off_asks_at_once_refuses_the_save_and_one_press_switches_it_on(step, kind):
    post, cid, url, cycles = step
    asked = post(f"add:{kind}").text
    assert re.search(r'id="open-needs-text" data-text-prompt >', asked) and 'value="free_text_on"' in asked
    refused = post("save", ["A?"], [kind])
    assert refused.status_code == 400 and pane(refused.text, "f") and cycles.questions[cid] == []
    on = post("free_text_on", ["A?"], [kind])
    assert on.status_code == 200 and re.search(r'name="free_text" value="1" checked', on.text)
    assert 'id="open-needs-text"' not in on.text and f'<option value="{kind}" selected>' in on.text
    assert post("save", ["A?"], [kind], free_text="1").status_code == 303


def test_same_text_twice_is_a_warning_not_a_refusal(step):
    post, cid, url, cycles = step
    r = post("save", ["Як справи?", "як  справи?"])
    assert r.status_code == 303 and len(cycles.questions[cid]) == 2
    assert "Такий самий текст уже є в питанні 1" in post("save", ["A?"]).text + step[0]("keep", ["A?", "a?"]).text


def test_next_saves_and_goes_on_and_an_error_opens_its_own_step(step):
    post, cid, url, cycles = step
    for target in ("f", "p", "s"):
        r = post(f"next:{target}", ["A?"])
        assert r.status_code == 303 and r.headers["location"] == f"{url}?saved=1&step={target}"
    assert cycles.questions[cid] == [("A?", False)]
    r = post("next:p", ["B?"], closes_at="2020-01-01T10:00")
    assert r.status_code == 400 and pane(r.text, "s") and cycles.questions[cid] == [("A?", False)]
    r = post("next:f", ["B?"], name="")
    assert r.status_code == 400 and pane(r.text, "s")  # the name is in the rules now
    assert post("save", ["A?"], at="s").headers["location"] == f"{url}?saved=1&step=s"
    assert post("go:from", ["A?"]).headers["location"] == f"{url}/questions/from"
    assert post("go:paste", ["A?"]).headers["location"] == f"{url}/questions"
    assert post("go:paste", [""]).status_code == 400


def test_remove_of_a_written_question_asks_once_and_enter_is_a_plain_save(step):
    post, cid, url, cycles = step
    ask = post("remove:0", ["A?", "B?"]).text
    assert "Видалити це питання разом із текстом?" in ask and 'value="confirm_remove:0"' in ask and len(rows(ask)) == 2
    assert len(rows(post("keep", ["A?", "B?"]).text)) == 2
    gone = post("confirm_remove:0", ["A?", "B?"]).text
    assert '>B?</textarea>' in gone and '>A?</textarea>' not in gone and pane(gone, "f")
    assert len(rows(post("remove:1", ["A?", ""]).text)) == 1  # nothing to lose: no question asked
    moved = post("down:0", ["A?", "B?"]).text
    assert "autofocus" in rows(moved)[1] and rows(moved)[1].endswith('>A?')
    page = moved[moved.index('id="setup-form"'):]
    assert re.search(r'<button[^>]*>', page).group(0).count('value="save"') == 1  # the button Enter presses


def test_pulse_wave_form_keeps_what_was_typed_when_refused():
    from veilback.web.screens.shell import templates
    text = templates.env.loader.get_source(templates.env, "pulse_series.html")[0]
    assert all(f"typed.{k}" in text for k in ("name", "closes_on", "dimension", "open_question"))


@db
def test_add_from_a_previous_cycle_through_the_routes(conns):  # noqa: F811
    admin, web, _ = conns
    client = make_app(web, enabled=True)

    class Repo:
        def get_scopes(self, conn, email):
            return {"surveys_admin"} if email == ADMIN else set()

    def me(request: Request, conn=None):
        return request.headers["x-user"]

    cycle_copy.register(client.app, Repo(), lambda: web, me, True, repo_cycles)
    source = seed_cycle(admin, "TEST source")
    admin.execute("UPDATE cycle_question SET has_comment = true, note = 'n' WHERE cycle_id = %s AND position = 1",
                  (source,))
    cid = admin.execute("INSERT INTO cycle (name) VALUES ('TEST target') RETURNING id").fetchone()[0]
    url = f"/app/admin/cycles/{cid}/questions/from"
    want = repo_cycles.list_questions(web, source)
    shown = client.get(url, params={"source": str(source)}, headers=as_(ADMIN)).text
    assert all(q["text"] in shown for q in want)
    data = {"source": str(source), "pick": [str(q["position"]) for q in want]}
    ask = client.post(url, data=data, headers=as_(ADMIN))
    assert ask.status_code == 400 and 'id="from-needs-text"' in ask.text and repo_cycles.list_questions(web, cid) == []
    done = client.post(url, data={**data, "enable": "1"}, headers=as_(ADMIN))
    assert done.status_code == 303 and done.headers["location"].endswith(f"?added={len(want)}&step=f")
    got = repo_cycles.list_questions(web, cid)
    assert [{**q, "position": 0} for q in got] == [{**q, "position": 0} for q in want]
    assert repo_cycles.get_cycle(web, cid)["free_text"] is True
    none = client.post(url, data={"source": str(source)}, headers=as_(ADMIN))
    assert none.status_code == 400 and "Позначте хоча б одне питання." in none.text
    admin.execute("UPDATE cycle SET status = 'launched' WHERE id = %s", (cid,))
    assert client.post(url, data=data, headers=as_(ADMIN)).status_code == 409


@db
def test_a_refused_add_does_not_switch_free_text_on(conns):  # noqa: F811
    from veilback.web import repo_copy
    admin, web, _ = conns
    cid = admin.execute("INSERT INTO cycle (name) VALUES ('TEST t') RETURNING id").fetchone()[0]
    item = [{"text": "a", "has_comment": True, "roles": ["self"]}]
    assert repo_copy.add_questions(web, cid, item, lambda rows: "no", True) == ("refused", "no")
    assert repo_cycles.get_cycle(web, cid)["free_text"] is False


def test_a_long_question_is_shown_in_full_and_a_line_break_is_stored_as_a_space(step):
    post, cid, url, cycles = step
    long = ("Колега пояснює свої рішення так, щоб їх можна було перевірити. " * 6).strip()
    typed = f"{long}\r\n\r\n  Другий абзац?"
    joined = f"{long} Другий абзац?"
    shown = post("add:score", [typed], q_text_self=["Свій\nтекст?"]).text  # not saved yet: already one line
    assert f">{joined}</textarea>" in shown and ">Свій текст?</textarea>" in shown
    assert f'rows="{len(joined) // 45 + 1}"' in rows(shown)[0] and 'maxlength="500"' in rows(shown)[0]
    assert post("save", [typed], q_text_self=["Свій\nтекст?"]).status_code == 303
    assert cycles.list_questions(None, cid)[0]["text"] == joined and cycles.stored[0]["text_self"] == "Свій текст?"


def test_one_press_on_the_preview_button_saves_and_opens_the_preview(step):
    post, cid, url, cycles = step
    assert 'name="action" value="go:preview"' in post("add:score").text
    assert post("go:preview", [""]).status_code == 400  # nothing is lost: the error stays on the questions
    sent = post("go:preview", ["Нове питання?"])
    assert sent.status_code == 303 and sent.headers["location"] == f"{url}/preview"
    assert [q["text"] for q in cycles.list_questions(None, cid)] == ["Нове питання?"]
