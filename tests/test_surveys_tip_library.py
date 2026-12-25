"""The library of recommendations (0160): the choice of a text, the screens and what the database keeps. The database
tests need VEILBACK_TEST_PG_ADMIN_URL (as in test_surveys_testkeys.py)."""
import datetime
import re
import uuid

import psycopg
import pytest

from veilback.core import tip_library as lib
from veilback.web import repo_tip_library as store
from test_surveys_form_templates import client
from test_surveys_testkeys import conns, db, dbname  # noqa: F401  (fixtures)

URL = "/app/admin/recommendations"
HIDDEN = {"shown": False}


def shown(mean):
    return {"shown": True, "mean": mean}


def row(name, low=1.0, high=3.0, role="any", group="any", state="approved", competency="Команда", day=1):
    return {"id": name, "competency": competency, "score_from": low, "score_to": high, "person_role": role,
            "low_group": group, "text_uk": name, "text_en": "", "state": state,
            "approved_at": datetime.datetime(2026, 1, day) if state == "approved" else None}


def name_of(library, score=2.5, role="employee", cells=None, competency="Команда"):
    got = lib.suggest(library, competency, score, role, cells or {})
    return got.item["id"] if got.status == lib.FOUND else got.status


# --- the choice
def test_only_a_low_shown_topic_gets_a_text_and_only_an_approved_one():
    one = [row("a")]
    assert [name_of(one, s) for s in (1.0, 3.0, 3.01, 4.2, None)] == ["a", "a", lib.NOT_NEEDED, lib.NOT_NEEDED, lib.NOT_NEEDED]
    assert name_of([row("a", state="draft"), row("b", state="retired")]) == lib.NO_MATCH
    assert name_of(one, competency="  команда ") == "a"
    assert name_of(one, competency="Інша") == name_of(one, competency=None) == name_of([]) == lib.NO_MATCH


def test_the_ranges_meet_also_for_a_score_with_two_digits():
    library = [row("low", 1.0, 2.0), row("mid", 2.1, 3.0)]
    assert [name_of(library, s) for s in (2.0, 2.04, 2.05, 2.1, 3.0)] == ["low", "low", "mid", "mid", "mid"]


def test_the_text_that_says_most_about_the_person_wins():
    low = {"manager": shown(2.0), "peer": shown(3.0), "report": shown(4.0), "self": shown(1.0)}
    any_, narrow = row("any"), row("narrow", 2.1, 3.0)
    peer, manager, reports = (row(g, group=g) for g in ("peer", "manager", "report"))
    boss = row("boss", role="manager")
    everything = [any_, narrow, peer, manager, reports, boss]
    assert name_of(everything, role="manager", cells=low) == "boss"
    assert name_of(everything, cells=low) == "manager"  # the lowest group first
    assert name_of([any_, narrow, peer, reports], cells=low) == "peer"
    assert name_of([any_, narrow, reports], cells=low) == "narrow"  # reports did not score low
    assert name_of([boss, reports], cells=low) == lib.NO_MATCH
    assert name_of([row("old"), row("new", day=2)]) == "new"
    assert name_of([manager], cells={"manager": shown(4.0), "manager2": shown(2.0)}) == "manager"


def test_a_hidden_group_never_changes_the_answer():  # the anonymity rule: whatever is under the hidden cell
    library = [row("any"), *(row(g, group=g) for g in ("manager", "peer", "report"))]
    visible = {"manager": shown(3.6), "report": shown(3.4)}
    nobody = lib.suggest(library, "Команда", 2.8, "manager", {})
    assert nobody.item["id"] == "any"
    # also a cell that wrongly carries its figure, or a truthy value that is not True
    for cell in (HIDDEN, {}, {"shown": False, "mean": 1.0}, {"shown": 1, "mean": 1.0}, {"mean": 1.0}, {"shown": True}):
        assert lib.suggest(library, "Команда", 2.8, "manager", {**visible, "peer": cell}) == nobody
        only_groups = lib.suggest(library[1:], "Команда", 2.8, "manager", {**visible, "peer": cell})
        assert only_groups == lib.Suggestion(lib.NO_MATCH)  # the mark for HR says nothing about it either
        with_low = lib.suggest(library, "Команда", 2.8, "manager", {"manager": shown(2.0), "peer": cell})
        assert with_low.item["id"] == "manager"


def test_the_form_is_checked():
    good = {"competency": " Команда  разом ", "score_from": "1", "score_to": "2,5", "person_role": "any",
            "low_group": "peer", "text_uk": " Раз \r\n\r\n два  три ", "text_en": ""}
    got = lib.parse(good)
    assert (got["competency"], got["score_to"], got["text_uk"]) == ("Команда разом", 2.5, "Раз\nдва три")
    for field, value in (("competency", " "), ("competency", "x" * 101), ("score_from", "0.9"), ("score_to", "3.1"),
                         ("score_to", "nan"), ("score_to", "2.55"), ("person_role", "boss"), ("low_group", "self"),
                         ("text_uk", " \n"), ("text_uk", "x" * 301), ("text_en", "a\n" * 7)):
        with pytest.raises(lib.BadText) as bad:
            lib.parse({**good, field: value})
        assert bad.value.field == field
    with pytest.raises(lib.BadText):
        lib.parse({**good, "score_from": "3", "score_to": "2"})


# --- the starters, the screens, the database
FORM = {"competency": "Тестова", "score_from": "1.0", "score_to": "3.0", "person_role": "any", "low_group": "any",
        "text_uk": "Перша дія\nДруга дія", "text_en": ""}


def signed(web, scopes):
    c = client(web, scopes)
    return c, re.search(r'name="csrf" value="([^"]+)"', c.get("/app/account").text).group(1)


@db
def test_the_starter_texts_are_complete_drafts_and_none_is_offered(conns):  # noqa: F811
    _, web, _ = conns
    items = [i for i in store.listing(web) if i["changed_by"] == "starter"]
    assert len(items) == 15 and {i["state"] for i in items} == {"draft"} and store.approved(web) == []
    for i in items:
        for text in (i["text_uk"], i["text_en"]):
            assert 1 <= len(text.splitlines()) <= lib.MAX_LINES and max(map(len, text.splitlines())) <= lib.MAX_LINE
        assert not re.search("[а-яіїєґ]", i["text_en"], re.I)
        assert len(i["text_en"].splitlines()) == len(i["text_uk"].splitlines())
        assert [h["action"] for h in store.history(web, i["id"])] == ["created"]


@db
def test_only_hr_reaches_any_page_or_action(conns):  # noqa: F811
    _, web, _ = conns
    item = str(store.listing(web)[0]["id"])
    for scopes in (set(), {"surveys_admin"}, {"surveys_exec"}, {"surveys_key_holder"}):
        c, csrf = signed(web, scopes)
        for path in (URL, f"{URL}/new", f"{URL}/{item}"):
            assert c.get(path).status_code == 403
        data = {**FORM, "csrf": csrf, "version": "1", "step": "approve"}
        for path in (URL, f"{URL}/{item}", f"{URL}/{item}/step"):
            assert c.post(path, data=data).status_code == 403
        assert URL not in c.get("/app/account").text
    assert store.get(web, item)["state"] == "draft" and store.get(web, item)["version"] == 1
    c, csrf = signed(web, {"surveys_hr"})
    assert URL in c.get("/app/account").text
    assert c.post(f"{URL}/{item}/step", data={"version": "1", "step": "approve"}).status_code == 403  # no csrf
    assert c.get(f"{URL}/{uuid.uuid4()}").status_code == 404


@db
def test_a_text_is_added_approved_changed_taken_back_and_retired(conns):  # noqa: F811
    admin, web, _ = conns
    cid = admin.execute("INSERT INTO cycle (name) VALUES ('TEST lib') RETURNING id").fetchone()[0]
    admin.execute("INSERT INTO cycle_question (cycle_id, position, question_id, text, competency) "
                  "VALUES (%s, 1, 'q1', 'Q?', 'тестова')", (cid,))
    c, csrf = signed(web, {"surveys_hr"})
    assert 'id="no-texts"' in c.get(URL).text

    bad = c.post(URL, data={**FORM, "csrf": csrf, "score_to": "4", "text_uk": "Мій <b>текст"})
    assert bad.status_code == 400 and "library-error" in bad.text and "Мій &lt;b&gt;текст" in bad.text  # kept, escaped
    made = c.post(URL, data={**FORM, "csrf": csrf})
    assert made.status_code == 303
    url = made.headers["location"].split("?")[0]
    item = url.split("/")[-1]
    assert c.post(URL, data={**FORM, "csrf": csrf}).status_code == 409  # the second click adds nothing

    def now():
        return store.get(web, item)

    def step(name, v=None):
        return c.post(f"{url}/step", data={"csrf": csrf, "version": str(v or now()["version"]), "step": name}).status_code

    def save(v=None, **changes):
        return c.post(url, data={**FORM, **changes, "csrf": csrf, "version": str(v or now()["version"])})

    assert lib.suggest(store.approved(web), "Тестова", 2.0, "employee", {}).status == lib.NO_MATCH
    assert step("approve") == 303 and step("approve") == 303  # a repeated click
    got = lib.suggest(store.approved(web), "Тестова", 2.0, "employee", {"peer": HIDDEN})
    assert str(got.item["id"]) == item and lib.text_of(got.item, "en") == FORM["text_uk"]
    assert now()["approved_by"] == "ann@x.test" and 'id="no-texts"' not in c.get(URL).text
    assert save().status_code == 303 and now()["state"] == "approved"  # nothing differs

    assert save(text_en="First").status_code == 303  # a change needs a new approval
    assert (now()["state"], now()["version"], now()["approved_by"]) == ("draft", 2, None)
    stale = save(v=1, text_uk="Старе вікно")
    assert stale.status_code == 409 and 'id="theirs"' in stale.text and "Старе вікно" in stale.text
    assert step("approve", v=1) == 409  # nobody approves words they have not seen
    assert step("approve") == 303 and step("take_back") == 303 and store.approved(web) == []
    assert step("retire") == 303 and save(text_uk="Нове").status_code == 409 and step("approve") == 409
    assert item not in c.get(URL).text and item in c.get(f"{URL}?state=retired").text
    assert step("restore") == 303 and step("nonsense") == 400
    assert c.post(url, data={**FORM, "csrf": csrf, "version": "x"}).status_code == 400
    assert [h["action"] for h in reversed(store.history(web, item))] == [
        "created", "approved", "changed", "approved", "taken_back", "retired", "restored"]
    assert {h["actor"] for h in store.history(web, item)} == {"ann@x.test"}
    c.cookies.set("sv-lang", "en", path="/app")
    assert "Taken out of use" in c.get(url).text


@db
def test_the_database_keeps_the_rules_for_the_web_role_too(conns):  # noqa: F811
    _, web, _ = conns
    item = store.create(web, lib.parse({**FORM, "competency": "База"}), "ann@x.test")

    def refused(error, sql):
        with pytest.raises(error):
            web.execute(sql, (item,))

    refused(psycopg.errors.RaiseException,  # changed and approved in one step
            "UPDATE recommendation SET text_uk = 'Інше', state = 'approved' WHERE id = %s")
    web.execute("UPDATE recommendation SET state = 'approved', changed_by = 'hr@x.test' WHERE id = %s", (item,))
    refused(psycopg.errors.RaiseException,  # new words under an old approval
            "UPDATE recommendation SET low_group = 'peer' WHERE id = %s")
    web.execute("UPDATE recommendation SET state = 'retired' WHERE id = %s", (item,))
    refused(psycopg.errors.RaiseException, "UPDATE recommendation SET state = 'approved' WHERE id = %s")
    for sql in ("UPDATE recommendation SET approved_by = 'x' WHERE id = %s",
                "UPDATE recommendation SET version = 9 WHERE id = %s", "DELETE FROM recommendation WHERE id = %s",
                "DELETE FROM recommendation_history WHERE recommendation_id = %s",
                "INSERT INTO recommendation_history (recommendation_id, version, action, actor) "
                "VALUES (%s, 1, 'approved', 'x')"):
        refused(psycopg.errors.InsufficientPrivilege, sql)
    with pytest.raises(psycopg.errors.CheckViolation):
        store.create(web, {**lib.parse(FORM), "score_to": 3.5}, "ann@x.test")
