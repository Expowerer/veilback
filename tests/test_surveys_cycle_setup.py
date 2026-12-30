"""Unit tests (TestClient, fake repos, no DB) of the cycle-setup screen: RULES C1-C3, R2, R3. SQL: tests/integration."""
import contextlib
import dataclasses
from datetime import datetime, timezone
import re
import types
import uuid

import pytest
from fastapi.testclient import TestClient

from veilback.web.screens.cycle_setup import apply_action
from veilback.web.settings import Settings
from veilback.web.web import create_app
from test_surveys_web_shell import STATE, FakeMsal, IdentityFake

SETTINGS = Settings("postgresql://surveys_web@h/surveys", "cid", "tid", "sec", "s" * 32, "https://surveys.test")


class FakeCycles:
    """In-memory stand-in for veilback.web.repo_cycles, with the same draft-only contract."""

    def __init__(self):
        self.cycles = {}
        self.questions = {}
        self.roles = {}

    def add(self, name, status="draft", view="summary", hr=False):
        cid = uuid.uuid4()
        self.cycles[cid] = {"id": cid, "name": name, "status": status, "real_run": False, "manager_report_view": view,
                            "hr_sees_comments": hr, "ai_paraphrase": False, "free_text": False,
                            "closes_at": None, "reviewer_mode": "employee", "report_access_level": "share",
                            "cycle_type": None, "peer_approver": None}
        self.questions[cid] = []
        return cid

    def list_cycles(self, conn):
        return [{**c, "question_count": len(self.questions[i])} for i, c in self.cycles.items()]

    def create_draft(self, conn, name, actor=None):
        return self.add(name)

    def get_cycle(self, conn, cid):
        return self.cycles.get(cid)

    def list_questions(self, conn, cid):
        roles = self.roles.get(cid) or [["self", "manager", "peer", "report"]] * len(self.questions[cid])
        return [{"position": i, "text": t, "has_comment": c, "roles": r}
                for i, ((t, c), r) in enumerate(zip(self.questions[cid], roles), 1)]

    def save_draft(self, conn, cid, name, view, hr, closes_at, questions, ai_paraphrase=False, free_text=False,
                   reviewer_mode="employee", report_access_level="share", cycle_type=None, peer_approver=None,
                   question_roles=None):
        if self.cycles[cid]["status"] != "draft":
            return False
        self.cycles[cid].update(name=name, manager_report_view=view, hr_sees_comments=hr, closes_at=closes_at,
                                  ai_paraphrase=ai_paraphrase, free_text=free_text, reviewer_mode=reviewer_mode,
                                  report_access_level=report_access_level, cycle_type=cycle_type,
                                  peer_approver=peer_approver)
        self.questions[cid] = list(questions)
        self.roles[cid] = question_roles
        return True


    # step 3 (C6-C9): the SQL is tested in tests/integration/test_surveys_cycle_setup_db.py
    people_repo = types.SimpleNamespace(directory=lambda conn: [], rows=lambda conn, cid: [])  # step «Учасники»
    people = ()
    calls = ()

    def list_people(self, conn, cid):
        return list(self.people)

    approved_peers = False

    def has_approved_peers(self, conn, cid):
        return self.approved_peers

    def directory_options(self, conn):
        return [{"work_email": "m@x.test", "display_name": "Mia"}]

    def generate_participants(self, conn, cid, actor):
        self.calls += (("generate", cid, actor),)
        return None if self.cycles[cid]["status"] != "draft" else {"self": 1, "manager": 1, "report": 1}

    def guest_options(self, conn, cid):
        return [{"work_email": "g@x.test", "display_name": "Guest G"}]

    def add_extra_reviewer(self, conn, cid, reviewee, reviewer, actor, max_peers):
        self.calls += (("guest", reviewee, reviewer, actor, max_peers),)
        return "not_draft" if self.cycles[cid]["status"] != "draft" else ("ok" if reviewer == "g@x.test" else "bad_reviewer")

    def set_manager(self, conn, cid, reviewee, manager, actor):
        self.calls += (("set_manager", reviewee, manager, actor),)
        return "bad_manager" if manager == reviewee else "ok"


class FakeRepo(IdentityFake):
    def __init__(self):
        self.scopes = {"ann@x.test": {"surveys_admin"}, "bob@x.test": {"surveys_hr"}}
        self.signins = []

    def sync_ages(self, conn):  # both copies freshly synced
        return {"directory": 60.0, "grants": 60.0}

    def record_signin(self, conn, email):  # FIXWEB sign-in marker (merged before SCRCYCLE)
        self.signins.append(email.lower())

    def get_person(self, conn, email):
        return {"work_email": email} if email in self.scopes else None

    def get_scopes(self, conn, email):
        return set(self.scopes.get(email, ()))

    def list_my_waves(self, conn, email):
        return []

    def list_peer_choices(self, conn, email):
        return []

    def list_my_cycles(self, conn, email):  # the landing page, used here only to read the session's CSRF token
        return []

    list_my_tasks = list_my_cycles


@pytest.fixture
def cycles():
    return FakeCycles()


@pytest.fixture
def msal():
    return FakeMsal()


@pytest.fixture
def client(cycles, msal):
    app = create_app(SETTINGS, connect=contextlib.nullcontext, repo=FakeRepo(), msal_app=msal, cycles_repo=cycles)
    return TestClient(app, base_url="https://surveys.test", follow_redirects=False)


def sign_in(client, msal, email="ann@x.test"):
    msal.email = email
    client.get("/app/login")
    client.get("/app/auth/callback", params={"state": STATE, "code": "c"})
    return re.search(r'name="csrf" value="([^"]+)"', client.get("/app/").text).group(1)


def test_c1_only_surveys_admin_reaches_any_cycle_route(client, msal, cycles):  # rule: C1
    cid = cycles.add("c1")
    assert client.get("/app/admin/cycles").status_code == 401  # not signed in
    token = sign_in(client, msal, "bob@x.test")  # signed in, scope is surveys_hr only
    assert client.get("/app/admin/cycles").status_code == 403
    assert client.get(f"/app/admin/cycles/{cid}").status_code == 403
    assert client.post("/app/admin/cycles", data={"csrf": token, "name": "n"}).status_code == 403
    assert client.post(f"/app/admin/cycles/{cid}", data={"csrf": token, "name": "n"}).status_code == 403
    assert len(cycles.cycles) == 1 and cycles.cycles[cid]["name"] == "c1"


def test_c1_csrf_required_on_create_and_save(client, msal, cycles):  # rule: C1
    cid = cycles.add("c1")
    sign_in(client, msal)
    assert client.post("/app/admin/cycles", data={"name": "n"}).status_code == 403
    assert client.post(f"/app/admin/cycles/{cid}", data={"name": "n", "csrf": "wrong"}).status_code == 403
    assert len(cycles.cycles) == 1 and cycles.cycles[cid]["name"] == "c1"


def test_c1_admin_creates_a_draft_with_r2_r3_defaults(client, msal, cycles):  # rule: C1, R2, R3
    token = sign_in(client, msal)
    r = client.post("/app/admin/cycles", data={"csrf": token, "name": "  Annual 2027 "})
    assert r.status_code == 303
    (cycle,) = cycles.cycles.values()
    assert r.headers["location"] == f"/app/admin/cycles/{cycle['id']}"
    assert (cycle["name"], cycle["status"], cycle["manager_report_view"], cycle["hr_sees_comments"]) == (
        "Annual 2027", "draft", "summary", False)
    assert client.post("/app/admin/cycles", data={"csrf": token, "name": "  "}).status_code == 400


def test_c2_save_keeps_question_order_comment_flag_and_settings(client, msal, cycles):  # rule: C2, R2, R3
    cid = cycles.add("c1")
    token = sign_in(client, msal)
    data = {"csrf": token, "name": "Renamed", "manager_report_view": "full", "hr_sees_comments": "1",
            "q_text": ["Third?", "First?", "Second?"], "q_type": ["score", "comment", "score"], "free_text": "1",
            "action": "save"}
    assert client.post(f"/app/admin/cycles/{cid}", data=data).status_code == 303
    assert cycles.questions[cid] == [("Third?", False), ("First?", True), ("Second?", False)]
    assert cycles.cycles[cid]["name"] == "Renamed"
    assert (cycles.cycles[cid]["manager_report_view"], cycles.cycles[cid]["hr_sees_comments"]) == ("full", True)
    # an unknown view falls back to the R2 default, an absent checkbox is off (R3)
    data.update(manager_report_view="raw")
    del data["hr_sees_comments"]
    client.post(f"/app/admin/cycles/{cid}", data=data)
    assert (cycles.cycles[cid]["manager_report_view"], cycles.cycles[cid]["hr_sees_comments"]) == ("summary", False)
    page = client.get(f"/app/admin/cycles/{cid}").text
    assert page.index("Third?") < page.index("First?") < page.index("Second?")
    assert "disabled" in page  # launch button: later unit (C3)


def test_c2_closing_time_is_kyiv_wall_time_future_only_and_optional(client, msal, cycles):  # rule: C2
    cid = cycles.add("c1")
    token = sign_in(client, msal)
    data = {"csrf": token, "name": "n", "q_text": ["Q?"], "action": "save", "closes_at": "2099-12-20T18:00"}
    assert client.post(f"/app/admin/cycles/{cid}", data=data).status_code == 303
    assert cycles.cycles[cid]["closes_at"] == datetime(2099, 12, 20, 16, 0, tzinfo=timezone.utc)  # Kyiv winter = UTC+2
    shown = client.get(f"/app/admin/cycles/{cid}").text
    assert 'name="closes_at" value="2099-12-20"' in shown and 'name="closes_time" value="18:00"' in shown
    for bad in ("2020-01-01T10:00", "soon", "2099-12-20T18:00+05:00"):
        r = client.post(f"/app/admin/cycles/{cid}", data={**data, "closes_at": bad})
        assert r.status_code == 400 and 'value="%s"' % bad.split("T")[0] in r.text  # what was typed stays
        assert cycles.cycles[cid]["closes_at"] == datetime(2099, 12, 20, 16, 0, tzinfo=timezone.utc)
    assert client.post(f"/app/admin/cycles/{cid}", data={**data, "closes_at": ""}).status_code == 303
    assert cycles.cycles[cid]["closes_at"] is None


def test_c2_list_editing_buttons_reorder_add_and_remove():  # rule: C2
    rows = [{"text": t, "has_comment": False} for t in "abc"]
    order = lambda rs: "".join(r["text"] for r in rs)
    assert order(apply_action(rows, "up:2")) == "acb"
    assert order(apply_action(rows, "down:0")) == "bac"
    assert order(apply_action(rows, "up:0")) == order(apply_action(rows, "down:2")) == "abc"
    assert order(apply_action(rows, "remove:1")) == "ac"
    assert order(apply_action(rows, "remove:9")) == order(apply_action(rows, "nonsense")) == "abc"
    assert order(apply_action(rows, "add")) == "abc" and len(apply_action(rows, "add")) == 4


def test_c1_c3_a_cycle_that_is_not_a_draft_refuses_edits(client, msal, cycles):  # rule: C1, C3
    cid = cycles.add("launched one", status="launched")
    token = sign_in(client, msal)
    assert client.post(f"/app/admin/cycles/{cid}", data={"csrf": token, "name": "x", "q_text": ["q"]}).status_code == 409
    assert client.post(f"/app/admin/cycles/{cid}", data={"csrf": token, "name": "x", "action": "add"}).status_code == 409
    assert cycles.cycles[cid]["name"] == "launched one" and cycles.questions[cid] == []
    page = client.get(f"/app/admin/cycles/{cid}").text
    assert "не чернетка" in page and "Зберегти" not in page


def test_c3_no_route_changes_status_and_unknown_cycle_is_404(client, msal, cycles):  # rule: C3
    token = sign_in(client, msal)
    cid = cycles.add("c1")
    client.post(f"/app/admin/cycles/{cid}", data={"csrf": token, "name": "c1", "status": "launched"})
    assert cycles.cycles[cid]["status"] == "draft"
    assert client.get(f"/app/admin/cycles/{uuid.uuid4()}").status_code == 404


def test_p3_ai_switch_saves_only_in_test_mode_and_is_disabled_otherwise(client, msal, cycles):  # rule: P3
    cid = cycles.add("c1")
    token = sign_in(client, msal)
    data = {"csrf": token, "name": "n", "q_text": ["Q?"], "action": "save", "ai_paraphrase": "1", "free_text": "1"}
    page = client.get(f"/app/admin/cycles/{cid}").text
    assert "ШІ переписує коментарі" in page and "Недоступно, поки не підтверджено" in page
    assert re.search(r'name="ai_paraphrase"[^>]*disabled', page)
    assert client.post(f"/app/admin/cycles/{cid}", data=data).status_code == 303
    assert cycles.cycles[cid]["ai_paraphrase"] is False  # a forged field is ignored outside test mode
    client.app.state.pulse_demo = True  # what pulse.register sets from settings.test_mode
    assert not re.search(r'name="ai_paraphrase"[^>]*disabled', client.get(f"/app/admin/cycles/{cid}").text)
    assert client.post(f"/app/admin/cycles/{cid}", data=data).status_code == 303
    assert cycles.cycles[cid]["ai_paraphrase"] is True
    assert re.search(r'name="ai_paraphrase"[^>]*checked', client.get(f"/app/admin/cycles/{cid}").text)


def test_c6_c8_c9_participants_routes_draft_only_admin_only_and_step_is_enabled(client, msal, cycles):  # rule: C6, C8, C9
    cid, locked = cycles.add("c1"), cycles.add("l", status="launched")
    token = sign_in(client, msal, "bob@x.test")
    assert client.post(f"/app/admin/cycles/{cid}/participants", data={"csrf": token}).status_code == 403
    token = sign_in(client, msal)
    page = client.get(f"/app/admin/cycles/{cid}").text
    assert 'data-tab="p"' in page and "Кого оцінюємо?" in page and "Додати гостя" not in page  # 0.1.4: the placeholder is gone
    assert "Згенерувати з довідника" not in page  # 0.1.6: «Уся компанія» on the same step does it
    r = client.post(f"/app/admin/cycles/{cid}/participants", data={"csrf": token, "action": "generate"})
    assert r.status_code == 303 and cycles.calls[-1] == ("generate", cid, "ann@x.test")
    data = {"csrf": token, "action": "set_manager", "reviewee": "Eve@x.test", "manager": " M@x.test "}
    assert client.post(f"/app/admin/cycles/{cid}/participants", data=data).status_code == 303
    assert cycles.calls[-1] == ("set_manager", "eve@x.test", "m@x.test", "ann@x.test")  # lower-cased, actor = session
    r = client.post(f"/app/admin/cycles/{cid}/participants", data={**data, "manager": "eve@x.test"})
    assert r.headers["location"].endswith("?p=bad")
    n = len(cycles.calls)
    for action in ("generate", "set_manager"):
        assert client.post(f"/app/admin/cycles/{locked}/participants",
                           data={**data, "action": action}).status_code == 409
    assert len(cycles.calls) == n
    assert "Додати до циклу" not in client.get(f"/app/admin/cycles/{locked}").text


def test_c8_c10_list_marks_a_manager_changed_for_this_cycle(client, msal, cycles, monkeypatch):  # rule: C8, C10
    cid = cycles.add("c1")
    person = lambda email, name, manager: {"email": email, "name": name, "department": "Dev", "manager": manager}  # noqa: E731
    row = lambda reviewee, reviewer, role: {"reviewee": reviewee, "reviewee_name": reviewee, "reviewer": reviewer,  # noqa: E731
                                            "reviewer_name": reviewer, "role": role, "approved": True}
    monkeypatch.setattr(cycles, "people_repo", types.SimpleNamespace(
        directory=lambda conn: [person("a@x.test", "Ann A", "m@x.test"), person("b@x.test", "Bob B", "m@x.test"),
                                person("m@x.test", "Mia", None), person("z@x.test", "Zed", None)],
        rows=lambda conn, cid: [row("a@x.test", "a@x.test", "self"), row("a@x.test", "m@x.test", "manager"),
                                row("b@x.test", "b@x.test", "self"), row("b@x.test", "z@x.test", "manager")]))
    sign_in(client, msal)
    page = client.get(f"/app/admin/cycles/{cid}").text
    assert page.count("змінено для цього циклу") == 1
    assert page.index("<b>b@x.test</b>") < page.index("змінено для цього циклу")
    assert "У циклі: 2" in page


def test_c11_close_only_a_launched_test_cycle_in_test_mode(client, msal, cycles, monkeypatch):  # rule: C11
    closed = []
    monkeypatch.setattr(cycles, "close_cycle", lambda conn, cid: closed.append(str(cid)) or True, raising=False)
    real = cycles.add("Річне ревʼю", status="launched")
    test = cycles.add("TEST H2", status="launched")
    draft = cycles.add("TEST draft")
    token = sign_in(client, msal)
    assert client.post(f"/app/admin/cycles/{test}/close", data={"csrf": token}).status_code == 409  # real mode: a name admits nothing
    client, token = client_in_test_mode(monkeypatch, cycles, "ann@x.test")
    assert "Закрити цикл" in client.get(f"/app/admin/cycles/{test}").text
    assert "Закрити цикл" not in client.get(f"/app/admin/cycles/{draft}").text
    assert client.post(f"/app/admin/cycles/{real}/close", data={"csrf": token}).status_code == 409  # not TEST
    assert client.post(f"/app/admin/cycles/{draft}/close", data={"csrf": token}).status_code == 409  # not launched
    assert client.post(f"/app/admin/cycles/{test}/close", data={"csrf": "wrong"}).status_code == 403  # CSRF
    assert closed == []
    r = client.post(f"/app/admin/cycles/{test}/close", data={"csrf": token})
    assert r.status_code == 303 and closed == [str(test)]
    client, token = client_in_test_mode(monkeypatch, cycles, "bob@x.test")  # surveys_hr only
    assert client.post(f"/app/admin/cycles/{test}/close", data={"csrf": token}).status_code == 403


def client_in_test_mode(monkeypatch, cycles, email):
    monkeypatch.setattr("veilback.web.web.list_test_users", lambda conn: [{"work_email": email, "display_name": email}])
    app = create_app(dataclasses.replace(SETTINGS, test_mode=True), connect=contextlib.nullcontext, repo=FakeRepo(), cycles_repo=cycles)
    c = TestClient(app, base_url="http://localhost", follow_redirects=False)
    csrf = lambda path: re.search(r'name="csrf" value="([^"]+)"', c.get(path).text).group(1)  # noqa: E731
    c.post("/app/test-login", data={"csrf": csrf("/app/login"), "email": email})
    return c, csrf("/app/")


def test_c11_dev_flag_closes_a_launched_test_cycle_with_real_sign_in(cycles, msal, monkeypatch):  # rule: C11 (K10.1)
    closed = []
    monkeypatch.setattr(cycles, "close_cycle", lambda conn, cid: closed.append(str(cid)) or True, raising=False)
    real = cycles.add("Річне ревʼю", status="launched")
    test = cycles.add("TEST H2", status="launched")
    app = create_app(dataclasses.replace(SETTINGS, dev_test_launch=True), connect=contextlib.nullcontext, repo=FakeRepo(),
                     msal_app=msal, cycles_repo=cycles)
    c = TestClient(app, base_url="https://surveys.test", follow_redirects=False)
    token = sign_in(c, msal)
    assert c.post(f"/app/admin/cycles/{real}/close", data={"csrf": token}).status_code == 303  # any name on dev
    assert c.post(f"/app/admin/cycles/{test}/close", data={"csrf": token}).status_code == 303
    assert closed == [str(real), str(test)]


def test_free_text_and_ai_default_off_and_a_conflict_is_refused_not_dropped(client, msal, cycles):  # product rule: opt-in
    cid = cycles.add("c1")
    token = sign_in(client, msal)
    page = client.get(f"/app/admin/cycles/{cid}").text
    assert re.search(r'name="free_text"(?![^>]*checked)', page) and not re.search(r'name="ai_paraphrase"[^>]*checked', page)
    client.app.state.pulse_demo = True
    data = {"csrf": token, "name": "n", "q_text": ["A?", "B?"], "q_type": ["comment", "comment"], "ai_paraphrase": "1",
            "action": "save"}
    r = client.post(f"/app/admin/cycles/{cid}", data=data)
    assert r.status_code == 400 and cycles.questions[cid] == []  # nothing saved, nothing silently dropped
    assert "Коментар — це вільний текст" in r.text and "Зовнішній ШІ працює лише з вільним текстом" in r.text
    plain = {**data, "q_type": ["score", "score"]}
    del plain["ai_paraphrase"]
    assert client.post(f"/app/admin/cycles/{cid}", data=plain).status_code == 303
    assert cycles.cycles[cid]["free_text"] is False and cycles.cycles[cid]["ai_paraphrase"] is False  # AI needs free text


def test_mode_and_access_level_save_unknown_falls_back_and_launched_is_refused(client, msal, cycles):  # lane S
    cid = cycles.add("c1")
    token = sign_in(client, msal)
    data = {"csrf": token, "name": "n", "q_text": ["A?"], "reviewer_mode": "admin", "report_access_level": "full",
            "action": "save"}
    assert client.post(f"/app/admin/cycles/{cid}", data=data).status_code == 303
    assert (cycles.cycles[cid]["reviewer_mode"], cycles.cycles[cid]["report_access_level"]) == ("admin", "full")
    client.post(f"/app/admin/cycles/{cid}", data={**data, "reviewer_mode": "x", "report_access_level": "all"})
    assert (cycles.cycles[cid]["reviewer_mode"], cycles.cycles[cid]["report_access_level"]) == ("employee", "share")
    cycles.cycles[cid]["status"] = "launched"
    assert client.post(f"/app/admin/cycles/{cid}", data=data).status_code == 409
    assert "disabled" in client.get(f"/app/admin/cycles/{cid}").text


def test_guest_reviewer_route_is_draft_only_admin_only_directory_only(client, msal, cycles):  # lane S
    cid = cycles.add("c1")
    token = sign_in(client, msal)
    url = f"/app/admin/cycles/{cid}/guest"
    cycles.people = [{"work_email": "bob@x.test", "display_name": "Bob", "department": "Dev", "manager": None,
                      "manager_name": None, "directory_manager": None, "reports": 0}]
    form = client.get(f"/app/admin/cycles/{cid}").text
    assert "Додати людину, яка оцінює" in form and "Guest G" in form and "не в POC" not in form
    data = {"csrf": token, "reviewee": "Bob@x.test", "reviewer": "g@x.test"}
    assert client.post(url, data=data).headers["location"].endswith("?p=guest")
    assert cycles.calls[-1] == ("guest", "bob@x.test", "g@x.test", "ann@x.test", 50)
    assert client.post(url, data={**data, "reviewer": "out@side.test"}).headers["location"].endswith("?p=guestbad")
    cycles.cycles[cid]["status"] = "launched"
    assert client.post(url, data=data).status_code == 409
    other = sign_in(client, msal, "bob@x.test")
    assert client.post(url, data={**data, "csrf": other}).status_code == 403


def test_a_pulse_wave_id_is_not_opened_by_the_360_setup_screens(client, msal, cycles):
    cid = cycles.add("TEST wave", status="draft")
    listed = cycles.list_cycles
    cycles.list_cycles = lambda conn: [c for c in listed(conn) if c["id"] != cid]  # the real one filters kind = '360'
    token = sign_in(client, msal)
    assert client.get(f"/app/admin/cycles/{cid}").status_code == 404
    for tail in ("", "/participants", "/guest", "/close", "/notify-closed"):
        assert client.post(f"/app/admin/cycles/{cid}{tail}", data={"csrf": token}).status_code == 404, tail
    assert not cycles.calls


def test_cycle_type_form_round_trip_and_list_label(client, msal, cycles):
    cid = cycles.add("c1")
    token = sign_in(client, msal)
    data = {"csrf": token, "name": "n", "q_text": ["Q?"], "action": "save", "cycle_type": "half_year"}
    assert client.post(f"/app/admin/cycles/{cid}", data=data).status_code == 303
    assert cycles.cycles[cid]["cycle_type"] == "half_year"
    assert re.search(r'value="half_year" selected', client.get(f"/app/admin/cycles/{cid}").text)
    assert "<td>Піврічний</td>" in client.get("/app/admin/cycles").text
    client.post(f"/app/admin/cycles/{cid}", data={**data, "cycle_type": "weekly"})  # unknown -> not set
    assert cycles.cycles[cid]["cycle_type"] is None


def test_manager_and_approver_modes_round_trip_and_approver_is_checked(client, msal, cycles):
    cid = cycles.add("c1")
    token = sign_in(client, msal)
    url = f"/app/admin/cycles/{cid}"
    data = {"csrf": token, "name": "n", "q_text": ["Q?"], "action": "save", "reviewer_mode": "manager",
            "peer_approver": "m@x.test"}
    assert client.post(url, data=data).status_code == 303
    assert (cycles.cycles[cid]["reviewer_mode"], cycles.cycles[cid]["peer_approver"]) == ("manager", None)
    for bad in ("", "out@side.test"):
        r = client.post(url, data={**data, "reviewer_mode": "approver", "peer_approver": bad})
        assert r.status_code == 400 and "Оберіть із довідника людину" in r.text
        assert cycles.cycles[cid]["reviewer_mode"] == "manager"
    assert client.post(url, data={**data, "reviewer_mode": "approver", "peer_approver": " M@x.test "}).status_code == 303
    assert (cycles.cycles[cid]["reviewer_mode"], cycles.cycles[cid]["peer_approver"]) == ("approver", "m@x.test")
    page = client.get(url).text
    assert re.search(r'value="approver" selected', page) and re.search(r'value="m@x.test" selected', page)
    kept = "Уже є затверджені колеги"
    assert kept not in page
    cycles.approved_peers = True
    assert kept in client.get(url).text
    client.post(url, data=data)  # manager mode: nothing to warn about
    assert kept not in client.get(url).text


def test_question_roles_round_trip_and_both_coverage_checks(client, msal, cycles):
    cid = cycles.add("c1")
    token = sign_in(client, msal)
    url = f"/app/admin/cycles/{cid}"
    data = {"csrf": token, "name": "n", "action": "save", "roles_form": "1", "q_text": ["A?", "B?"],
            "role_self": ["0"], "role_manager": ["0", "1"], "role_peer": ["1"], "role_report": ["1"]}
    assert client.post(url, data=data).status_code == 303
    assert cycles.roles[cid] == [["self", "manager"], ["manager", "peer", "report"]]
    page = client.get(url).text
    assert re.search(r'name="role_self" value="0" checked', page)
    assert not re.search(r'name="role_self" value="1" checked', page)
    # 0.1.20: a role with no question switches that form type off instead of being refused
    assert client.post(url, data={**data, "role_report": []}).status_code == 303
    assert cycles.roles[cid] == [["self", "manager"], ["manager", "peer"]]
    assert client.post(url, data=data).status_code == 303
    r = client.post(url, data={**data, "role_manager": ["0"], "role_peer": [], "role_report": [], "role_self": ["0"]})
    assert r.status_code == 400 and "хоча б одну роль" in r.text  # B? has no role left
    assert cycles.roles[cid] == [["self", "manager"], ["manager", "peer", "report"]]  # nothing saved
    moved = client.post(url, data={**data, "action": "down:0"}).text  # the boxes move with their question
    assert re.search(r'name="role_self" value="1" checked', moved)
    assert not re.search(r'name="role_self" value="0" checked', moved)
