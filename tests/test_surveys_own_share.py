"""A person opens their own report to one more reader (migration 0300), cycles with `owner_rules`: who may give it, who
may read it and through which address, when it ends. On a real Postgres, as `surveys_web`."""
import datetime

import psycopg
import pytest

from test_surveys_access import (DIRECT, app_of, browsers, built, check, choose, draft, hr_right, launch_and_build, post, release, send_all, url)
from test_surveys_access_act_as import act, admin, stop
from test_surveys_archive import close
from test_surveys_assistant import PG, call, env, mail  # noqa: F401 (env is a fixture)
from veilback.web import repo_report
from veilback.web.screens import own_share

pytestmark = pytest.mark.skipif(not PG, reason="VEILBACK_TEST_PG_DSN not set")

ANN = mail("ann")
NO_MANAGER = {**DIRECT, "ann": (False, ())}  # ann's direct manager receives no report of hers
OTHERS = ("mgr", "boss", "adm", "exec", "key", "eve", "bob", "box")
ALL = ("ann", "hr", *OTHERS)


def opened(env, hr_summaries=False, **kw):  # noqa: F811
    """A cycle whose reports are open to their people -> (cid, browsers, app)."""
    cid = draft(env)
    choose(env, cid, **kw)
    if hr_summaries:
        env.db.execute("UPDATE cycle SET summaries_for_hr = true WHERE id = %s", (cid,))
    launch_and_build(env, cid)
    app = app_of(env)
    people = browsers(app, *ALL)
    assert check(people["hr"], cid).status_code == 303
    assert release(people["hr"], cid).status_code == 303
    assert env.db.execute("SELECT released_at FROM report WHERE cycle_id = %s AND reviewee = %s",
                          (cid, ANN)).fetchone()["released_at"]
    return cid, people, app


def give(browser, cid, who="hr", until=None):
    until = until or (own_share.today() + datetime.timedelta(30)).isoformat()
    return post(browser, url(cid) + "/own-share", recipient=mail(who), until=until)


def code(response):
    assert response.status_code == 303, response.status_code
    return response.headers["location"].split("open=")[1].split("#")[0]


def number(env):  # noqa: F811
    return env.db.execute("SELECT max(id) AS n FROM report_self_share").fetchone()["n"]


def reads(browser, share) -> bool:
    page, live = browser.get(f"/app/own-shared/{share}"), browser.get(f"/app/own-shared/{share}/live")
    assert (page.status_code, live.status_code) in ((200, 204), (403, 403), (401, 401))  # 401: gone from the directory
    return page.status_code == 200


def test_the_person_opens_to_hr_sees_each_opening_and_takes_it_back(env):  # noqa: F811
    cid, people, app = opened(env)
    page = people["ann"].get(url(cid)).text
    assert 'id="own-share"' in page and mail("hr") in page.split('id="own-share-to"')[1]
    assert mail("mgr") not in page.split('id="own-share-to"')[1].split("</select>")[0]  # a recipient already
    assert code(give(people["ann"], cid)) == "ok"
    share = number(env)
    assert code(give(people["ann"], cid)) == "already"

    got = people["hr"].get(f"/app/own-shared/{share}")
    assert got.status_code == 200 and "no-store" in got.headers["cache-control"]
    # the same report as the person's: every question and group, and nothing to take away or write
    for present in ("zzLOOSE", "Самооцінка", 'id="own-shared-note"', 'class="printoff"', "own_shared.js"):
        assert present in got.text, present
    for absent in ("<form", "export.csv", "/print", "data-print", 'id="own-share"', 'id="share"', 'id="feedback"',
                   'id="trend"', "Підтвердити ознайомлення"):
        assert absent not in got.text.split('class="noexport"')[1], absent
    for who in (*OTHERS, "ann"):
        assert not reads(people[who], share), who
    assert f"/app/own-shared/{share}" in people["hr"].get("/app/reports").text
    for who in (*OTHERS, "ann"):
        assert "/app/own-shared/" not in people[who].get("/app/reports").text, who
    assert "/app/own-shared/" not in people["hr"].get("/app/reports?mine=1").text
    # no other way in: the report address shows HR the totals only, the file, the print view and the old links refuse
    assert 'id="hr-scores"' in people["hr"].get(url(cid)).text
    assert "zzLOOSE" not in people["hr"].get(url(cid)).text
    for address in (url(cid) + "/print", url(cid) + "/export.csv", f"/app/own-shared/{share}/print",
                    f"/app/own-shared/{share}/export.csv", f"/app/shared/{share}"):
        assert people["hr"].get(address).status_code in (403, 404), address
    assert post(people["ann"], url(cid) + "/share", recipient=mail("eve")).status_code == 403
    key = env.connect_assistant("hr")
    assert call(app, key, "report", cycle=str(cid), person=ANN)[0] is None

    listed = people["ann"].get(url(cid)).text.split('id="own-share-list"')[1].split("</table>")[0]
    assert "Hr" in listed and listed.count(f".{own_share.today().year} ") == 1  # one opening, with its time
    assert [d for _, d in env.views() if "own share" in d]  # and HR's journal of openings has it

    assert post(people["ann"], f"{url(cid)}/own-share/{share}/withdraw").status_code == 303
    assert not reads(people["hr"], share)
    assert "/app/own-shared/" not in people["hr"].get("/app/reports").text
    assert "Забрано" in people["ann"].get(url(cid)).text
    assert post(people["ann"], f"{url(cid)}/own-share/{share}/withdraw").status_code == 403


def test_only_the_person_opens_and_takes_back(env):  # noqa: F811
    cid, people, app = opened(env)
    for who in ("hr", *OTHERS):
        assert give(people[who], cid, "eve").status_code == 403, who
        assert give(people[who], cid).status_code == 403, who
    assert code(give(people["ann"], cid, "eve")) == "recipient"  # not on the HR list, not the manager
    assert code(give(people["ann"], cid, "mgr")) == "recipient"  # receives the report anyway
    assert code(give(people["ann"], cid, "ann")) == "recipient"
    assert number(env) is None
    assert code(give(people["ann"], cid)) == "ok"
    share = number(env)
    for who in ("hr", *OTHERS):
        assert post(people[who], f"{url(cid)}/own-share/{share}/withdraw").status_code == 403, who
    # an administrator acting as the person or as the reader gets neither the right nor the report
    acting = act(admin(env), "ann")
    assert give(acting, cid).status_code == 403
    assert post(acting, f"{url(cid)}/own-share/{share}/withdraw").status_code == 403
    page = acting.get(url(cid))
    assert page.status_code == 200 and 'id="own-share-to"' not in page.text
    stop(acting)
    assert not reads(act(acting, "hr"), share)
    with env.web() as conn, pytest.raises(psycopg.errors.InsufficientPrivilege):
        conn.execute("UPDATE report_self_share SET ended_at = NULL")


def test_a_manager_who_is_no_recipient_reads_without_comments(env):  # noqa: F811
    cid, people, _ = opened(env, hr_summaries=True, chosen=NO_MANAGER)
    assert people["mgr"].get(url(cid)).status_code == 403
    assert code(give(people["ann"], cid, "mgr")) == "ok"
    share = number(env)
    page = people["mgr"].get(f"/app/own-shared/{share}").text
    assert "Ви бачите оцінки, без коментарів." in page and "competency-summary" not in page
    assert people["mgr"].get(url(cid)).status_code == 403  # the report's own address stays closed
    for who in ("hr", "boss", "adm"):
        assert not reads(people[who], share), who
    env.db.execute("UPDATE directory SET manager_email = %s WHERE person_key = 'k-ann'", (mail("boss"),))
    assert not reads(people["mgr"], share) and not reads(people["boss"], share)
    env.db.execute("UPDATE directory SET manager_email = %s WHERE person_key = 'k-ann'", (mail("mgr"),))
    assert not reads(people["mgr"], share)  # ended for good


@pytest.mark.parametrize("how", ["of HR", "named as protected"])
def test_a_protected_report_goes_to_the_direct_manager_only(env, how):  # noqa: F811
    hr_right(env, "boss")
    if how == "of HR":
        hr_right(env, "ann")
    cid, people, _ = opened(env, viewers=("hr", "boss"), chosen=NO_MANAGER,
                            protected=("ann",) if how != "of HR" else ())
    page = people["ann"].get(url(cid)).text
    options = page.split('id="own-share-to"')[1].split("</select>")[0]
    assert 'id="own-share-protected"' in page and mail("mgr") in options
    assert mail("hr") not in options and mail("boss") not in options
    for who in ("hr", "boss"):
        assert code(give(people["ann"], cid, who)) == "protected", who
    assert "колегам з HR його відкрити не можна" in people["ann"].get(url(cid) + "?open=protected").text
    assert number(env) is None
    assert code(give(people["ann"], cid, "mgr")) == "ok"
    assert reads(people["mgr"], number(env))


def test_hr_reads_the_summaries_only_when_the_cycle_said_so(env):  # noqa: F811
    cid, people, _ = opened(env, hr_summaries=True)
    assert 'id="own-share-hr"' in people["ann"].get(url(cid)).text
    assert code(give(people["ann"], cid)) == "ok"
    page = people["hr"].get(f"/app/own-shared/{number(env)}").text
    assert "competency-summary" in page and "Ви бачите оцінки та узагальнення коментарів." in page


def test_a_person_who_gets_the_hr_right_later_closes_the_access_of_hr(env):  # noqa: F811
    cid, people, _ = opened(env)
    assert code(give(people["ann"], cid)) == "ok"
    share = number(env)
    assert reads(people["hr"], share)
    hr_right(env, "ann")
    assert not reads(people["hr"], share)


def test_the_end_date(env):  # noqa: F811
    cid, people, _ = opened(env)
    today = own_share.today()
    for bad in ("", "soon", (today - datetime.timedelta(1)).isoformat(), (today + datetime.timedelta(91)).isoformat()):
        assert code(post(people["ann"], url(cid) + "/own-share", recipient=mail("hr"), until=bad)) == "date", bad
    assert f'value="{(today + datetime.timedelta(30)).isoformat()}"' in people["ann"].get(url(cid)).text
    assert code(give(people["ann"], cid, until=(today + datetime.timedelta(90)).isoformat())) == "ok"
    assert code(give(people["ann"], cid, until=today.isoformat())) == "already"
    share = number(env)
    env.db.execute("UPDATE report_self_share SET until_day = %s", (today,))
    assert reads(people["hr"], share)  # the last day counts
    env.db.execute("UPDATE report_self_share SET until_day = %s", (today - datetime.timedelta(1),))
    assert not reads(people["hr"], share)
    assert "Закінчився" in people["ann"].get(url(cid)).text


@pytest.mark.parametrize("event", ["right", "directory", "closed"])
def test_it_ends_for_good(env, event):  # noqa: F811
    cid, people, _ = opened(env)
    assert code(give(people["ann"], cid)) == "ok"
    share = number(env)
    assert reads(people["hr"], share)
    if event == "right":
        env.db.execute("DELETE FROM directory_grant WHERE person_key = 'k-hr'")
    elif event == "directory":
        row = env.db.execute("DELETE FROM directory WHERE person_key = 'k-hr' RETURNING *").fetchone()
    else:
        env.db.execute("UPDATE report SET checked_at = now(), checked_by = %s WHERE cycle_id = %s "
                       "AND released_at IS NULL", (mail("hr"), cid))
        env.db.execute("UPDATE report SET released_at = now() WHERE cycle_id = %s AND released_at IS NULL", (cid,))
        env.db.execute("INSERT INTO published_counts (cycle_id, destroyed) VALUES (%s, 8)", (cid,))
        env.db.execute("UPDATE cycle SET status = 'released' WHERE id = %s", (cid,))
        close(env, cid)
    assert not reads(people["hr"], share)
    assert env.db.execute("SELECT ended_at FROM report_self_share").fetchone()["ended_at"]
    if event == "right":
        hr_right(env, "hr")
    elif event == "directory":
        env.db.execute("INSERT INTO directory (work_email, display_name, department, person_key) VALUES (%s, %s, %s, %s)",
                       (row["work_email"], row["display_name"], row["department"], row["person_key"]))
    else:
        close(env, cid, on=False)
    assert not reads(people["hr"], share)


def test_a_directory_sync_keeps_it(env):  # noqa: F811
    cid, people, _ = opened(env)
    assert code(give(people["ann"], cid)) == "ok"
    with env.db.transaction():
        env.db.execute("CREATE TEMP TABLE kept ON COMMIT DROP AS SELECT * FROM directory")
        env.db.execute("DELETE FROM directory")
        env.db.execute("INSERT INTO directory SELECT * FROM kept")
    assert reads(people["hr"], number(env))


def test_no_block_and_no_right_outside_an_opened_report_of_a_new_cycle(env):  # noqa: F811
    old = env.cycle("released", new_rules=False)
    new = built(env)  # built, not opened to anybody yet
    people = browsers(app_of(env), "ann", "hr")
    assert 'id="own-share"' not in people["ann"].get(url(old)).text
    assert give(people["ann"], old).status_code == 403
    assert give(people["ann"], new).status_code in (403, 404)
    assert check(people["hr"], new).status_code == 303
    assert give(people["ann"], new).status_code in (403, 404)
    assert number(env) is None


def test_figures_of_several_reports_count_the_reader(env):  # noqa: F811
    cid, people, _ = opened(env)
    with env.web() as conn:
        before = conn.execute("SELECT " + repo_report.READER_KNOWS + " AS k FROM report r WHERE r.cycle_id = %s "
                              "AND r.reviewee = %s", (False, mail("eve"), mail("eve"), mail("eve"), cid, ANN)).fetchone()
        assert not before["k"]
    assert code(give(people["ann"], cid)) == "ok"
    with env.web() as conn:
        assert conn.execute("SELECT " + repo_report.READER_KNOWS + " AS k FROM report r WHERE r.cycle_id = %s AND "
                            "r.reviewee = %s", (False, mail("hr"), mail("hr"), mail("hr"), cid, ANN)).fetchone()["k"]


def test_one_letter_to_the_reader_without_a_score_and_none_after_taking_back(env, monkeypatch):  # noqa: F811
    cid, people, _ = opened(env)
    assert code(give(people["ann"], cid)) == "ok"
    letters = [text for kind, text in send_all(env, monkeypatch, cid).get(mail("hr"), ()) if kind == "report_self_shared"]
    assert len(letters) == 1 and "https://s.test/app/reports" in letters[0]
    assert not any(word in letters[0] for word in ("4.00", "3.00", "високий", "Ann", ANN))
    assert not [k for k, _ in send_all(env, monkeypatch, cid).get(mail("hr"), ()) if k == "report_self_shared"]
    assert post(people["ann"], f"{url(cid)}/own-share/{number(env)}/withdraw").status_code == 303
    env.db.execute("DELETE FROM notify_outbox WHERE kind = 'report_self_shared'")
    assert not [k for k, _ in send_all(env, monkeypatch, cid).get(mail("hr"), ()) if k == "report_self_shared"]
