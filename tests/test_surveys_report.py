"""Unit tests (TestClient, fake repo, no DB) of the report page: RULES A1/A3/A8 (only published figures), R2, R3, R5.
SQL: the read queries are in veilback/web/repo_report.py; the shape of `payload` is veilback/core/report_build.py."""
import contextlib
import datetime
import uuid

import pytest
from fastapi.testclient import TestClient

from veilback.web import repo_report, repo_share, testkeys
from veilback.web.screens.report import access, build_view
from veilback.web.settings import Settings
from veilback.web.web import create_app
from test_surveys_cycle_setup import FakeRepo
from test_surveys_web_shell import STATE, FakeMsal

SETTINGS = Settings("postgresql://surveys_web@h/surveys", "cid", "tid", "sec", "s" * 32, "https://surveys.test")
QUESTIONS = [("q1", "Комунікація"), ("q2", "Планування"), ("q3", "Якість")]
SECRET = "ТАЄМНИЙ-КОМЕНТАР-КОЛЕГИ"


def cell(mean, n=None, band=None):
    return {"shown": True, "mean": mean, **({"n": n} if n else {}), **({"band": band} if band else {})}


def payload():
    hidden = {"shown": False}
    def q(qid, comments):
        return {"question": qid, "groups": {"self": cell(4.5, 1), "manager": cell(3.5, 1), "peer": cell(4.2, 5, "mixed"),
                                            "report": hidden}, "average": cell(4.1), "comments": comments}
    return {"questions": [q("q1", {"self": ["моє"], "peer": [SECRET]}), q("q2", {}), q("q3", {})],
            "total": {"question": "TOTAL", "groups": {"self": cell(4.5), "manager": cell(3.5), "peer": cell(4.2),
                                                       "report": hidden}, "average": cell(4.1), "comments": {}}}


def test_a1_a8_hidden_group_has_no_numbers_and_the_radar_skips_it():  # rule: A1, A8
    view = build_view(payload(), QUESTIONS, include_comments=True)
    hidden = view["rows"][0]["cells"]["report"]
    assert hidden == {"shown": False}
    assert view["rows"][0]["cells"]["peer"]["n"] == 5 and view["rows"][0]["cells"]["peer"]["band"]
    assert view["rows"][0]["cells"]["manager"]["single"] and view["rows"][0]["cells"]["self"]["single"]  # A3
    assert [s["group"] for s in view["radar"]["series"]] == ["self", "manager", "peer"]  # nothing drawn at 0
    assert all(s["closed"] for s in view["radar"]["series"])
    assert build_view(payload(), QUESTIONS[:2], True)["radar"] is None  # a radar needs 3 axes


def test_r2_r3_access_matrix():  # rule: R2, R3
    ok = lambda **kw: access(**{"is_own": False, "is_manager": False, "scopes": set(), "view": "summary",
                                "hr_sees_comments": False, **kw})
    assert ok() is None
    assert ok(is_own=True) == {"comments": True}  # own report
    assert ok(is_manager=True) == {"comments": False}  # R2 default
    assert ok(is_manager=True, view="full") == {"comments": True}
    assert ok(is_manager=True, view="raw") == {"comments": False}
    assert ok(scopes={"surveys_hr"}) == {"comments": False}  # R3 default
    assert ok(scopes={"surveys_hr"}, hr_sees_comments=True) == {"comments": True}
    assert ok(scopes={"surveys_admin"}) is None  # no other scope opens a report


class FakeReports:
    def __init__(self, released=True, view="summary", hr=False, corrected=None, flagged=False):
        self.flagged = flagged  # system-held test keys (0057)
        self.cid = uuid.uuid4()
        self.row = {"cycle_id": self.cid, "cycle_name": "H2", "manager_report_view": view, "hr_sees_comments": hr,
                    "reviewee": "ann@x.test", "reviewee_name": "Ann", "payload": payload(),
                    "released_at": datetime.datetime(2026, 12, 15), "corrected_at": corrected} if released else None
        self.managers = {"mgr@x.test"}
        self.owner = "ann@x.test"  # the address of the PERSON the report is about today (a rename moves it)
        self.assigned = {"self": 1, "manager": 1, "peer": 5, "report": 0}

    def install(self, monkeypatch):
        monkeypatch.setattr(testkeys, "is_flagged", lambda conn, cid: self.flagged)
        monkeypatch.setattr(repo_report, "get_report", lambda conn, cid, rev: self.row)
        monkeypatch.setattr(repo_report, "is_manager_of", lambda conn, email, cid, rev: email in self.managers)
        monkeypatch.setattr(repo_report, "is_reviewee", lambda conn, email, cid, rev: email == self.owner)
        monkeypatch.setattr(repo_report, "get_questions",
                            lambda conn, cid: [{"question_id": i, "text": t} for i, t in QUESTIONS])
        monkeypatch.setattr(repo_report, "list_visible", lambda conn, email, hr: [])
        monkeypatch.setattr(repo_report, "assigned_roles", lambda conn, cid, rev: self.assigned)
        monkeypatch.setattr(repo_share, "section", lambda conn, email, cid, rev: None)  # SQL: test_surveys_report_share
        monkeypatch.setattr(repo_share, "shared_with_me", lambda conn, email: [])


def open_report(monkeypatch, email, owner=None, **kw):
    fake = FakeReports(**kw)
    fake.owner = owner or fake.owner
    fake.install(monkeypatch)
    repo = FakeRepo()
    repo.scopes = {"ann@x.test": set(), "mgr@x.test": set(), "hr@x.test": {"surveys_hr"}, "eve@x.test": set(), "ann.new@x.test": set()}
    msal = FakeMsal()
    client = TestClient(create_app(SETTINGS, connect=contextlib.nullcontext, repo=repo, msal_app=msal),
                        base_url="https://surveys.test", follow_redirects=False)
    msal.email = email
    client.get("/app/login")
    client.get("/app/auth/callback", params={"state": STATE, "code": "c"})
    return client.get(f"/app/reports/{fake.cid}/ann@x.test")


@pytest.mark.parametrize("email,kw,sees_comments", [
    ("ann@x.test", {}, True), ("mgr@x.test", {}, False), ("mgr@x.test", {"view": "full"}, True),
    ("hr@x.test", {}, False), ("hr@x.test", {"hr": True}, True)])
def test_r2_r3_the_page_shows_comments_only_where_the_right_says(monkeypatch, email, kw, sees_comments):  # rule: R2, R3
    r = open_report(monkeypatch, email, **kw)
    assert r.status_code == 200
    assert (SECRET in r.text) == sees_comments
    assert "n=5" in r.text and "<svg" in r.text and "http" not in r.text  # no third-party chart code


def test_a_report_of_a_cycle_on_test_keys_says_there_is_no_anonymity(monkeypatch):
    for who in ("ann@x.test", "mgr@x.test", "hr@x.test"):
        assert testkeys.NO_ANONYMITY in open_report(monkeypatch, who, flagged=True).text
        assert testkeys.NO_ANONYMITY not in open_report(monkeypatch, who).text


def test_v3_a_corrected_report_says_updated_with_the_date(monkeypatch):  # rule: V3
    assert "оновлено 17.12.2026" in open_report(monkeypatch, "ann@x.test", corrected=datetime.datetime(2026, 12, 17)).text
    assert "оновлено" not in open_report(monkeypatch, "ann@x.test").text


def test_stranger_gets_403_and_an_unreleased_report_404_for_those_with_a_right(monkeypatch):  # rule: R1, R5
    assert open_report(monkeypatch, "eve@x.test").status_code == 403
    assert open_report(monkeypatch, "eve@x.test", released=False).status_code == 403  # same answer: no existence leak
    assert open_report(monkeypatch, "ann@x.test", released=False).status_code == 404


def test_p3_the_report_says_which_comments_are_paraphrased_and_which_are_quotes():  # rule: P3
    def peer_block(pl):
        return next(b for b in build_view(pl, QUESTIONS, True)["comments"][0]["blocks"] if b["group"] == "peer")
    pl = payload()
    pl["questions"][0]["comments"] = {"peer": ["переписано", "дослівно"]}
    pl["questions"][0]["comment_src"] = {"peer": ["ai", "quote"]}
    block = peer_block(pl)
    assert [i["kind"] for i in block["entries"]] == ["ai", "quote"] and block["ai"] is True
    pl["questions"][0].pop("comment_src")  # an older report without marks: no chips, nothing breaks
    assert [i["kind"] for i in peer_block(pl)["entries"]] == [None, None]


def test_a_group_with_no_assigned_raters_says_none_not_too_few_answers(monkeypatch):
    assigned = {"self": 1, "manager": 1, "peer": 5, "report": 0}
    cells = build_view(payload(), QUESTIONS, False, assigned)["rows"][0]["cells"]
    assert cells["report"]["none"] and not cells["peer"].get("none")  # a shown group is never "none"
    assert "немає</span>" in open_report(monkeypatch, "ann@x.test").text
    assert not build_view(payload(), QUESTIONS, False, {**assigned, "report": 3})["rows"][0]["cells"]["report"].get("none")


def test_avatar_initials_are_first_plus_last():
    from veilback.web.screens.shell import name_initials
    assert [name_initials(n) for n in ("Оксана Мельник", "Іван Петро Коваль", "Madonna", "")] == ["ОМ", "ІК", "M", "?"]


def test_w3_a_reused_address_cannot_open_the_previous_persons_report_but_a_rename_can(monkeypatch):  # rule: W3
    # the report's person now sits at ann.new@x.test; ann@x.test belongs to someone else since
    assert open_report(monkeypatch, "ann@x.test", owner="ann.new@x.test").status_code == 403
    assert open_report(monkeypatch, "ann.new@x.test", owner="ann.new@x.test").status_code == 200  # old URL, same person


def _split_payload():
    pl = payload()
    off = {"shown": False, "asked": False}
    pl["questions"][0]["groups"]["report"] = dict(off)
    pl["questions"][0]["groups"]["peer"] = dict(off)
    pl["questions"][0]["comments"] = {}
    return pl


def test_a_question_not_asked_to_a_group_shows_a_dash_and_the_total_is_labelled(monkeypatch):  # rule: A1
    view = build_view(_split_payload(), QUESTIONS, include_comments=True)
    assert view["mixed_roles"] and view["rows"][0]["cells"]["peer"] == {"shown": False, "asked": False}
    assert not build_view(payload(), QUESTIONS, include_comments=True)["mixed_roles"]
    original = FakeReports.__init__
    monkeypatch.setattr(FakeReports, "__init__", _with_payload(payload(), original))
    plain = open_report(monkeypatch, "ann@x.test").text
    assert 'id="mixed-roles"' not in plain and "not-asked" not in plain
    monkeypatch.setattr(FakeReports, "__init__", _with_payload(_split_payload(), original))
    html = open_report(monkeypatch, "ann@x.test").text
    assert 'id="mixed-roles"' in html and html.count("not-asked") == 2  # the two unasked cells, never "too few"
    # "report" reads "too few" on q1, q2, q3, Total and in q1's comment block; unasked on q1 removes the cell and the block
    assert (plain.count("Недостатньо відповідей"), html.count("Недостатньо відповідей")) == (5, 3)


def _with_payload(pl, init):  # raters assigned in every group, so a hidden cell reads "too few answers"
    def build(self, **kw):
        init(self, **kw)
        self.row["payload"] = pl
        self.assigned = {"self": 1, "manager": 1, "peer": 5, "report": 3}
    return build


def test_an_unasked_group_gets_no_too_few_answers_comment_block():  # rule: A6
    pl = _split_payload()
    pl["questions"][0]["comments"] = {"self": ["моє"]}
    blocks = build_view(pl, QUESTIONS, include_comments=True)["comments"][0]["blocks"]
    assert [b["group"] for b in blocks] == ["self", "manager"] or [b["group"] for b in blocks] == ["self"]
    assert not {"peer", "report"} & {b["group"] for b in blocks}
