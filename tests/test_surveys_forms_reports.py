"""The sidebar, the home page line about one's own report, the openings journal and the demo heat map: what each one
shows to whom. The database tests run the real SQL under the web role."""
import uuid

from veilback.web import repo_heatmap, repo_report, repo_team, repo_viewlog
from veilback.web.screens.shell import nav_groups
from test_surveys_archive import app_of, browsers, needs_db
from test_surveys_assistant import both_rules, env, mail, rules  # noqa: F401  (fixtures)


def menu(path, has_team=True):
    return {i["label"]: i["on"] for g in nav_groups(set(), path, "me@x.test", has_team) for i in g["items"]}


def test_my_team_is_in_the_menu_only_with_something_to_list():  # 9.8
    assert "Моя команда" in menu("/app/") and "Моя команда" not in menu("/app/", has_team=False)
    assert menu("/app/team", has_team=False)["Моя команда"]  # the page one is on stays marked


def test_somebody_elses_report_is_not_marked_as_my_report():  # 9.8
    cid = uuid.uuid4()
    assert menu(f"/app/reports/{cid}/me@x.test")["Мій звіт"] and menu("/app/reports")["Мій звіт"]
    assert not menu(f"/app/reports/{cid}/other@x.test")["Мій звіт"]


@needs_db
def test_the_menu_asks_who_has_anybody_to_list(env):  # noqa: F811
    with env.web() as conn:
        assert [repo_team.has_anyone(conn, mail(who)) for who in ("mgr", "boss", "ann", "eve")] == [True, True, False, False]
    people = browsers(app_of(env), "mgr", "eve")
    assert ['href="/app/team"' in people[who].get("/app/").text for who in ("mgr", "eve")] == [True, False]


@both_rules
@needs_db
def test_the_home_page_links_only_an_opened_own_report(env):  # noqa: F811  (8.5)
    closed = env.cycle("closed")
    ann = browsers(app_of(env), "ann")["ann"]
    with env.web() as conn:
        assert repo_report.own_published(conn, mail("ann")) == []
    assert "data-my-report" not in ann.get("/app/").text
    cid = env.cycle("released")
    with env.web() as conn:
        assert [(r["cycle_id"], r["reviewee"]) for r in repo_report.own_published(conn, mail("ann"))] == [(cid, mail("ann"))]
    page = ann.get("/app/").text
    assert page.count("data-my-report") == 1 and f"/app/reports/{cid}/" in page and str(closed) not in page.split(
        "data-my-report")[1].split("</div>")[0]


@both_rules
@needs_db
def test_equal_openings_of_one_minute_are_one_row_with_their_number(env):  # noqa: F811  (8.3)
    cid = env.cycle("released")
    mgr = browsers(app_of(env), "mgr")["mgr"]
    for _ in range(2):
        assert mgr.get(f"/app/reports/{cid}/{mail('ann')}").status_code == 200
    with env.web() as conn:
        rows = repo_viewlog.openings(conn, cid)
    # older cycles write a repeat within ten minutes once; two rows only when the minute turned between the openings
    assert rows and sum(r["times"] for r in rows) == (2 if env.new_rules else 1)


@needs_db
def test_no_demo_heat_map_beside_a_real_cycle(env):  # noqa: F811  (8.7)
    hr = browsers(app_of(env), "hr")["hr"]
    with env.web() as conn:
        assert repo_heatmap.any_cycle(conn) is False
    assert "демо-дані" in hr.get("/app/heatmap").text
    env.cycle("draft")
    with env.web() as conn:
        assert repo_heatmap.any_cycle(conn) is True
    assert "демо-дані" not in hr.get("/app/heatmap").text
