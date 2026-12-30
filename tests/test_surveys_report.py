"""Unit tests (TestClient, fake repo, no DB) of the report page: RULES A1/A3/A8 (only published figures), R2, R3, R5.
SQL: the read queries are in veilback/web/repo_report.py; the shape of `payload` is veilback/core/report_build.py."""
import contextlib
import datetime
import re
import uuid

import pytest
from fastapi.testclient import TestClient

from veilback.core import trend
from veilback.core.team_average import team_average
from veilback.core.report_crypto import ReportKeyError
from veilback.core.tips import tips
from veilback.web import repo_report, repo_share, repo_viewlog, testkeys
from veilback.web.screens.report import access, build_view, radar_notes
from veilback.web.screens.report_export import to_csv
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
    assert [s["group"] for s in view["radar"]["series"]] == ["self", "manager", "peer", "avg"]  # nothing drawn at 0
    assert [label["text"] for label in view["radar"]["labels"]] == ["1. Комунікація", "2. Планування", "3. Якість"]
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
        self.team = []  # the other reports of the department: (payload, known) rows
        self.earlier = None  # the previous published report this viewer may open

    def install(self, monkeypatch):
        monkeypatch.setattr(testkeys, "is_flagged", lambda conn, cid: self.flagged)
        monkeypatch.setattr(repo_report, "get_report", lambda conn, cid, rev: self.row)
        monkeypatch.setattr(repo_report, "is_manager_of", lambda conn, email, cid, rev: email in self.managers)
        monkeypatch.setattr(repo_report, "is_reviewee", lambda conn, email, cid, rev: email == self.owner)
        monkeypatch.setattr(repo_report, "get_questions",
                            lambda conn, cid: [{"question_id": i, "text": t} for i, t in QUESTIONS])
        monkeypatch.setattr(repo_report, "list_visible", lambda conn, email, hr: [])
        monkeypatch.setattr(repo_report, "team_reports", lambda conn, cid, rev, email, hr: self.team)
        monkeypatch.setattr(repo_report, "earlier_report", lambda conn, cid, rev, email, hr: self.earlier)
        monkeypatch.setattr(repo_report, "assigned_roles", lambda conn, cid, rev: self.assigned)
        monkeypatch.setattr(repo_share, "section", lambda conn, email, cid, rev: None)  # SQL: test_surveys_report_share
        monkeypatch.setattr(repo_share, "shared_with_me", lambda conn, email: [])


def open_report(monkeypatch, email, owner=None, broken_get=None, **kw):
    fake = FakeReports(**kw)
    fake.owner = owner or fake.owner
    fake.install(monkeypatch)
    if broken_get:
        monkeypatch.setattr(repo_report, "get_report", broken_get)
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
    assert not re.search(r"\bn=\d", r.text) and "<svg" in r.text and "http" not in r.text  # no third-party chart code


def test_the_page_asks_for_the_view_log_before_it_shows_a_report(monkeypatch):  # 0096
    seen = []
    monkeypatch.setattr(repo_viewlog, "record", lambda conn, request, email, cid, who, via: seen.append((email, who, via)))
    assert open_report(monkeypatch, "mgr@x.test").status_code == 200
    assert seen == [("mgr@x.test", ["ann@x.test"], repo_viewlog.PAGE)]

    def broken(*a):
        raise RuntimeError("cannot write the audit row")
    monkeypatch.setattr(repo_viewlog, "record", broken)
    with pytest.raises(RuntimeError):  # no row, no report
        open_report(monkeypatch, "mgr@x.test")


def test_a_missing_report_key_is_a_503_page_that_shows_nothing(monkeypatch):  # 0095
    def closed(conn, cid, reviewee):
        raise ReportKeyError("SURVEYS_REPORT_KEY is not set")
    r = open_report(monkeypatch, "ann@x.test", broken_get=closed)
    assert r.status_code == 503 and SECRET not in r.text and "Звіти зараз недоступні" in r.text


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
    # "report" reads "too few" on q1, q2, q3 and Total (a hidden group has no comment block); unasked on q1 removes that cell
    assert (plain.count("Недостатньо відповідей"), html.count("Недостатньо відповідей")) == (4, 3)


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


# --- the report after the HR demo: short titles, the team column, comments by author, no empty blocks ---

def _team(*people):
    """(average of every question and of the total, the viewer can open that report)."""
    def one(mean):
        c = cell(mean) if mean is not None else {"shown": False}
        return {"questions": [{"question": q, "average": c} for q, _ in QUESTIONS], "total": {"average": c}}
    return [{"payload": one(mean), "known": known} for mean, known in people]


@pytest.mark.parametrize("people,out", [
    ([(3.0, False), (4.0, False)], None),  # two others
    ([(3.0, False), (4.0, False), (None, False)], None),  # a hidden average does not count
    ([(3.0, False), (4.0, False), (5.0, False)], 4.0),
    ([(3.0, True), (4.0, True), (5.0, True)], 4.0),  # the viewer sees every one of them anyway
    ([(3.0, True), (4.0, True), (5.0, True), (2.0, False)], None),  # minus the known three = one person's score
    ([(3.0, True), (4.0, False), (5.0, False)], None),  # two unknown: their mean would follow
    ([(3.0, True), (4.0, False), (5.0, False), (4.0, False)], 4.0)])
def test_team_average_is_over_others_and_cannot_be_subtracted_to_one_or_two_people(people, out):
    assert team_average(people) == out


def test_the_team_column_shows_the_others_average_or_says_too_few_people():
    team = _team((3.0, False), (3.5, False), (4.1, False))
    view = build_view(payload(), QUESTIONS, True, team=team)
    assert view["rows"][0]["team"]["text"] == view["total"]["team"]["text"] == "3.5"  # own 4.1 is not in it
    assert build_view(payload(), QUESTIONS, True, team=team[:2])["rows"][0]["team"] == {"shown": False}
    assert build_view(payload(), QUESTIONS, True)["team"] is False  # a shared view gets no column


def test_the_page_and_the_csv_carry_the_team_column(monkeypatch):
    def fill(team):
        init = FakeReports.__init__
        def build(self, **kw):
            init(self, **kw)
            self.team = team
        monkeypatch.setattr(FakeReports, "__init__", build)
    fill(_team((3.0, False), (3.5, False), (4.1, False)))
    html = open_report(monkeypatch, "ann@x.test").text
    assert '<th role="columnheader">Середнє команди</th>' in html and '<span class="chip s4">3.5</span>' in html
    one_question = _team((3.0, False), (3.5, False), (4.1, False))
    for member in one_question:
        member["payload"]["questions"][1]["average"] = {"shown": False}
    fill(one_question)
    assert "замало людей" in open_report(monkeypatch, "ann@x.test").text
    fill([])  # no department, or nobody else in it: no column at all
    none = open_report(monkeypatch, "ann@x.test").text
    assert "Середнє команди" not in none and "team-note" not in none


def test_the_team_note_names_the_persons_department_for_hr(monkeypatch):
    init = FakeReports.__init__

    def build(self, **kw):
        init(self, **kw)
        self.team = _team((3.0, False), (3.5, False), (4.1, False))
    monkeypatch.setattr(FakeReports, "__init__", build)
    for who in ("hr@x.test", "ann@x.test"):
        assert "середня оцінка інших людей відділу" in open_report(monkeypatch, who).text


def test_an_open_question_with_nothing_to_show_keeps_one_neutral_line():
    pl = payload()
    meta = {"q2": {"scored": False}}
    seen = []
    for question in ({}, {"groups": {"peer": {"shown": False}}, "comments": {}}):  # nobody answered / too few did
        pl["questions"][1] = {"question": "q2", **question}
        view = build_view(pl, QUESTIONS, True, meta=meta)
        assert [(q["text"], q["blocks"]) for q in view["no_answers"]] == [(QUESTIONS[1][1], [])]
        ctx = {"report": {"reviewee_name": "A", "cycle_name": "C", "released_at": datetime.datetime(2026, 12, 1)},
               "view": view, "cal": None, "comments_allowed": True}
        seen.append(to_csv(ctx).decode("utf-8-sig"))
    assert seen[0] == seen[1] and "Немає відповідей, які можна показати." in seen[0]
    assert build_view(pl, QUESTIONS, False, meta=meta)["no_answers"] == []  # no comment rights: no comment section


def test_the_page_shows_the_open_questions_line_in_both_comment_views(monkeypatch):
    install = FakeReports.install

    def patched(self, mp):
        install(self, mp)
        self.row["payload"]["questions"][1] = {"question": "q2"}
        mp.setattr(repo_report, "get_questions", lambda conn, cid: [
            {"question_id": i, "text": t, "scored": i != "q2"} for i, t in QUESTIONS])
    monkeypatch.setattr(FakeReports, "install", patched)
    page = open_report(monkeypatch, "ann@x.test")
    assert "Немає відповідей, які можна показати." in page.text


def test_a_long_question_is_a_short_title_that_opens_to_the_full_text():
    long = "Наскільки людина допомагає колегам розібратися у складних задачах і ділиться тим, що знає сама?"
    rows = build_view(payload(), [("q1", long), ("q2", "Планування: чи вчасно"), ("q3", "Якість")], False,
                      meta={"q3": {"title": "Ще коротше"}})["rows"]
    assert rows[0]["short"].endswith("…") and len(rows[0]["short"]) <= 61 and long.startswith(rows[0]["short"][:-1])
    assert [r["short"] for r in rows[1:]] == ["Планування", "Ще коротше"]


def test_the_table_folds_the_full_question_and_the_comments_switch_to_by_author(monkeypatch):
    client_page = open_report(monkeypatch, "ann@x.test")
    assert "?comments=author#feedback" in client_page.text and "<h3>Колеги" in client_page.text
    by = build_view(payload(), QUESTIONS, True)["by_author"]
    assert [g["title"] for g in by] == ["Самооцінка", "Колеги"]
    assert [(q["text"], b["texts"]) for q, b in by[1]["items"]] == [("Комунікація", [SECRET])]


def test_an_empty_comment_leaves_no_block_and_no_scored_question():
    pl = payload()
    pl["questions"][1]["comments"] = {"peer": ["   "]}
    pl["questions"][0]["comments"] = {"peer": [SECRET, ""]}
    pl["questions"][0]["comment_src"] = {"peer": ["ai", "quote"]}
    view = build_view(pl, QUESTIONS, True, {"self": 1, "manager": 1, "peer": 5, "report": 3})
    assert [(q["text"], [b["group"] for b in q["blocks"]]) for q in view["comments"]] == [("Комунікація", ["peer"])]
    assert view["comments"][0]["blocks"][0]["entries"] == [{"text": SECRET, "kind": "ai"}]


def test_the_radar_axes_are_the_competencies_with_the_figures_of_their_table_rows():  # rule: A1, A8
    meta = {qid: {"competency": name} for qid, name in (("q1", "Команда"), ("q2", "Результат"), ("q3", "Дуже довга назва компетенції номер три"))}
    view = build_view(payload(), QUESTIONS, True, meta=meta)
    radar = view["radar"]
    assert radar["by_competency"] and [x["text"] for x in radar["labels"]] == ["Команда", "Результат", "Дуже довга назва комп…"]
    others = next(s for s in radar["series"] if s["group"] == "avg")
    assert len(others["points"]) == 3 and others["points"][0][1] == pytest.approx(160 - 110 * view["sections"][0]["head"]["average"]["mean"] / 5)
    two = build_view(payload(), QUESTIONS, True, meta={"q1": {"competency": "Команда"}})["radar"]
    assert not two["by_competency"] and len(two["labels"]) == 3  # fewer than three named ones: the questions


def test_an_earlier_cycle_is_compared_only_where_both_show_a_figure_for_the_same_text():  # rule: A1
    old = payload()
    old["questions"][0]["average"] = cell(3.6)
    old["questions"][1]["average"] = {"shown": False}
    previous = {"cycle_name": "H1", "released_at": None, "payload": old, "questions": [
        {"question_id": "q1", "text": " комунікація "}, {"question_id": "q2", "text": "Планування"},
        {"question_id": "q3", "text": "Інший текст"}]}
    meta = {qid: {"competency": "Робота"} for qid, _ in QUESTIONS}
    got = build_view(payload(), QUESTIONS, False, meta=meta, previous=previous)["trend"]["sections"][0]
    assert got["rows"][0] == {"n": 1, "label": "Комунікація", "known": True, "now": "4.1", "before": "3.6", "diff": "+0.5"}
    assert [r["known"] for r in got["rows"]] == [True, False, False]  # hidden before; not asked before
    assert got["head"] == {"known": True, "now": "4.1", "before": "3.6", "diff": "+0.5"}  # the matched question only
    assert build_view(payload(), QUESTIONS, False)["trend"] is None


def test_a_text_used_twice_in_a_cycle_is_not_matched():
    assert trend.match([("A", 4.0), ("A", 3.0)], [("a", 2.0)]) == [None, None]
    assert trend.match([("A", 4.0)], [("a", 2.0), ("A ", 1.0)]) == [None]


def test_the_page_and_the_csv_carry_the_comparison(monkeypatch):
    fake = FakeReports()
    fake.earlier = {"cycle_id": uuid.uuid4(), "cycle_name": "ПОПЕРЕДНІЙ-H1", "payload": payload(),
                    "released_at": datetime.datetime(2026, 6, 1),
                    "reviewee": "ann@x.test", "report_access_level": "full"}
    fake.install(monkeypatch)
    msal = FakeMsal()
    client = TestClient(create_app(SETTINGS, connect=contextlib.nullcontext, repo=FakeRepo(), msal_app=msal),
                        base_url="https://surveys.test", follow_redirects=False)
    msal.email = "ann@x.test"
    client.get("/app/login")
    client.get("/app/auth/callback", params={"state": STATE, "code": "c"})
    fake.row.update(report_access_level="full", audit_ref=uuid.uuid4())
    monkeypatch.setattr("veilback.web.holders.audit", lambda *a, **kw: None)
    url = f"/app/reports/{fake.cid}/ann@x.test"
    page = client.get(url)
    assert 'id="trend"' in page.text and "ПОПЕРЕДНІЙ-H1" in page.text and "<td>0.0</td>" in page.text
    assert "ПОПЕРЕДНІЙ-H1" in client.get(url + "/export.csv").content.decode("utf-8-sig")
    assert 'id="no-previous"' not in page.text
    fake.earlier = None  # nothing to compare with: no block and no line about it
    alone = client.get(url).text
    assert 'id="trend"' not in alone and 'id="no-previous"' not in alone


def test_tips_go_to_the_two_lowest_shown_topics_and_use_no_hidden_figure():  # rule: A1
    got = tips([("A", 4.6, None), ("B", None, None), ("C", 2.9, 0.5), ("D", 3.5, -0.4)])
    assert [(t["name"], t["mean"], len(t["actions"])) for t in got] == [("C", "2.9", 3), ("D", "3.5", 2)]
    assert got[0]["actions"][:2] != got[1]["actions"] and all(t["sign"] for t in got)
    assert tips([("A", 2.0, None), ("B", None, None)]) == []  # one shown figure: nothing to rank
    view = build_view(payload(), QUESTIONS, False, meta={"q1": {"competency": "Команда"}, "q2": {"competency": "Результат"}})
    assert [t["name"] for t in view["tips"]] == ["Команда", "Результат"]


def test_0123_the_layout_change_shows_exactly_the_groups_that_were_shown_before():  # rule: A1
    view = build_view(payload(), QUESTIONS, include_comments=True, assigned={"self": 1, "manager": 1, "peer": 5, "report": 2})
    cells = [(row["n"], g, c.get("text")) for row in view["rows"] for g, c in row["cells"].items()]
    assert cells == [(n, g, text) for n in (1, 2, 3)
                     for g, text in (("self", "4.5"), ("manager", "3.5"), ("peer", "4.2"), ("report", None))]
    assert {g: c.get("text") for g, c in view["total"]["cells"].items()} == {
        "self": "4.5", "manager": "3.5", "peer": "4.2", "report": None}


@pytest.mark.parametrize("assigned,reason", [
    (2, "приховано: замало відповідей, щоб показати анонімно"), (0, "у цій групі нікого немає")])
def test_0123_the_radar_names_an_absent_group_with_its_reason_and_tables_the_same_figures(assigned, reason):
    notes = radar_notes(build_view(payload(), QUESTIONS, True, assigned={"self": 1, "manager": 1, "peer": 5, "report": assigned}))
    assert notes["absent"] == [("Підлеглі", reason)] and not notes["partial"]
    assert notes["heads"] == ["Самооцінка", "Керівник", "Колеги", "Підлеглі", "Середнє"]
    assert notes["rows"] == [(name, ["4.5", "3.5", "4.2", reason, "4.1"])
                                      for name in ("1. Комунікація", "2. Планування", "3. Якість")]


def test_0123_the_page_is_summary_then_scores_then_comments_and_every_comment_looks_the_same(monkeypatch):
    text = open_report(monkeypatch, "ann@x.test").text
    assert text.index('id="report-overview"') < text.index('class="body scores"') < text.index('id="feedback"')
    overview = text[text.index('id="report-overview"'):text.index('class="body scores"')]
    assert all(f">{figure}<" in overview for figure in ("4.1", "4.5", "3.5", "4.2")) and "0.0" not in overview
    assert overview.count('class="stat') == 6  # the grid, the total and the four groups
    assert f'<div class="theme comment">{SECRET}</div>' in text and '<div class="theme comment">моє</div>' in text
    assert 'class="radar-absent' in text and "Радар у вигляді таблиці" in text


def test_0123_the_page_opens_with_how_to_read_it_and_the_radar_and_the_receipt_step_aside(monkeypatch):
    import types
    from veilback.web.screens import shell
    info = {"description_uk": "Чує інших", "description_en": ""}
    monkeypatch.setattr(shell, "_competency_info", lambda request: lambda name: info)
    install = FakeReports.install

    def patched(self, mp):
        install(self, mp)
        mp.setattr(repo_report, "get_questions", lambda conn, cid: [
            {"question_id": i, "text": t, "competency": "Команда"} for i, t in QUESTIONS])
    monkeypatch.setattr(FakeReports, "install", patched)
    text = open_report(monkeypatch, "ann@x.test").text
    assert text.index('id="report-intro"') < text.index('id="report-overview"') < text.index('class="body scores"')
    assert '<details class="sec" id="radar">' in text  # folded
    assert '<summary>Опис</summary>' in text and "Чує інших" in text
    assert text.count('id="hidden-why"') == 1 and "n — це скільки людей" not in text
    assert 'data-label="Колеги"' in text and '<table role="table">' in text  # the phone layout stays a table
    assert 'id="rc-check"' not in text  # the receipt check is on the home page
