"""The rules `files_within_rights` and `hr_full_report` (migration 0330): files of what the reader sees, and what HR
reads of a report its person opened to them. On a real Postgres, as `surveys_web`."""
import re

import pytest

from test_surveys_access import (DIRECT, REVIEWED, app_of, browsers, check, choose, draft, hr_right,
                                 launch_and_build, post, release, url)
from test_surveys_access_act_as import act, admin, stop
from test_surveys_assistant import PG, env, mail  # noqa: F401 (env is a fixture)
from test_surveys_own_share import code, give, number
from test_surveys_report_export import csv_table, page_table, read_csv
from veilback.core.rule_switches import BY_CODE
from veilback.web.screens import answer_form
from veilback.web.screens.shell import templates

pytestmark = pytest.mark.skipif(not PG, reason="VEILBACK_TEST_PG_DSN not set")

FILES, HR_FULL = "files_within_rights", "hr_full_report"
SUMMARY = "comments_summary"  # comments on a page opened to HR need it beside HR_FULL
NO_SUMMARY = "Узагальнення коментарів немає."  # the summary block of a competency (no comments were written)
OTHERS = ("mgr", "boss", "adm", "exec", "key", "eve", "bob", "box")


def switch(env, *codes):  # noqa: F811
    env.db.execute("UPDATE rule_switch SET is_on = (code = ANY(%s))", (list(codes),))


def opened(env, *codes, level="full", release_all=True, sql=None, **kw):  # noqa: F811
    """A cycle launched with these switches on, its reports open -> (cid, browsers, app)."""
    switch(env, *codes)
    cid = draft(env)
    choose(env, cid, **kw)
    env.db.execute("UPDATE cycle SET report_access_level = %s WHERE id = %s", (level, cid))
    if sql:
        env.db.execute(sql, (cid,))
    launch_and_build(env, cid)
    app = app_of(env)
    people = browsers(app, "ann", "hr", *OTHERS)
    assert check(people["hr"], cid).status_code == 303
    assert release(people["hr"], cid).status_code == 303
    if release_all:
        for who in REVIEWED:
            if who != "ann":
                assert check(people["hr"], cid, mail(who)).status_code == 303
                assert release(people["hr"], cid, mail(who)).status_code == 303
        assert not env.db.execute("SELECT 1 FROM report WHERE cycle_id = %s AND released_at IS NULL", (cid,)).fetchall()
    return cid, people, app


def exports(env):  # noqa: F811
    return [(r["actor"], r["detail"].split(";")[0]) for r in env.db.execute(
        "SELECT actor, detail FROM cycle_audit WHERE action = 'report_export' ORDER BY id").fetchall()]


def flat(table):
    """A row as its figures and words: the page writes the level beside a figure, the file in words of its own."""
    table = [row if len(row) > 1 else [] for row in table]
    return [[c for c in re.split(r"[ ·]+", " ".join(row[1:] if row and row[0].startswith("Компетенція:") else row).replace(",", "."))
             if c not in ("низький", "середній", "високий")] for row in table]


def cells(response):
    return [c for r in read_csv(response) for c in r]


def test_the_two_rules_are_built(env):  # noqa: F811
    rows = env.db.execute("SELECT code, built, is_on FROM rule_switch WHERE code = ANY(%s)", ([FILES, HR_FULL],)).fetchall()
    assert sorted((r["code"], r["built"], r["is_on"]) for r in rows) == [(FILES, True, False), (HR_FULL, True, False)]
    assert BY_CODE[FILES].built and BY_CODE[HR_FULL].built


def test_switched_off_nothing_changes_and_a_launched_cycle_never_does(env):  # noqa: F811
    cid, people, _ = opened(env)
    assert code(give(people["ann"], cid)) == "ok"
    share = number(env)
    pages = {"ann": url(cid), "hr": url(cid), "mgr": url(cid)}
    opened_page = people["hr"].get(f"/app/own-shared/{share}").text
    before = {who: people[who].get(path).text for who, path in pages.items()}
    listed = people["mgr"].get("/app/reports").text
    switch(env, FILES, HR_FULL)  # turned on after the launch: this cycle keeps its promise
    for who, path in pages.items():
        assert people[who].get(path).text == before[who], who
    assert people["mgr"].get("/app/reports").text == listed and 'id="file-list"' not in listed
    assert people["hr"].get(f"/app/own-shared/{share}").text == opened_page
    assert "competency-summary" not in opened_page and "/export.csv" not in opened_page
    for who in ("ann", "hr", "mgr"):
        assert people[who].get(url(cid) + "/export.csv").status_code == 403, who
    for path in (f"/app/own-shared/{share}/export.csv", f"/app/own-shared/{share}/print"):
        assert people["hr"].get(path).status_code == 403
    assert people["hr"].get(url(cid) + "/print").status_code == 403
    assert post(people["mgr"], f"/app/report-files/{cid}", kind="csv").status_code == 403
    assert exports(env) == []


def test_each_reader_gets_the_page_they_see_and_the_person_sees_who_made_a_file(env):  # noqa: F811
    cid, people, _ = opened(env, FILES, sql="UPDATE cycle SET summaries_for_hr = true WHERE id = %s")
    page = people["ann"].get(url(cid)).text
    assert 'id="export-csv"' in page and 'id="files-made"' not in page
    for who in ("ann", "mgr"):
        seen = people[who].get(url(cid)).text
        got = people[who].get(url(cid) + "/export.csv")
        rows = read_csv(got)
        assert rows[0][0] == "Файл зробили" and rows[0][1].startswith(mail(who))
        assert flat(csv_table(rows)) == flat(page_table(seen)), who
        assert (NO_SUMMARY in cells(got)) == ("competency-summary" in seen) and NO_SUMMARY in cells(got), who
        assert got.headers["content-disposition"] == f'attachment; filename="report-360-{cid}.csv"'
        printed = people[who].get(url(cid) + "/print")
        assert printed.status_code == 200 and 'class="file-by"' in printed.text and NO_SUMMARY in printed.text
    # HR: the scores page shows the summaries (the cycle said so), a file without consent holds scores only
    seen = people["hr"].get(url(cid)).text
    assert NO_SUMMARY in seen and 'id="hr-files"' in seen
    got = people["hr"].get(url(cid) + "/export.csv")
    rows = read_csv(got)
    assert got.status_code == 200 and ["Компетенція", "Оцінка", "Рівень"] in rows
    assert not {NO_SUMMARY, "Колеги", "Керівник", "Самооцінка", "zzLOOSE"} & set(cells(got))
    printed = people["hr"].get(url(cid) + "/print")
    assert printed.status_code == 200 and NO_SUMMARY not in printed.text and "zzLOOSE" not in printed.text
    for who in ("boss", "adm", "exec", "key", "eve", "bob", "box"):
        for path in ("/export.csv", "/print"):
            assert people[who].get(url(cid) + path).status_code == 403, who
    made = people["ann"].get(url(cid)).text.split('id="files-made"')[1].split("</table>")[0]
    assert made.count("<tr><td>") == 4 and "Hr" in made and "Mgr" in made and "Ann" not in made
    assert 'id="files-made"' not in people["mgr"].get(url(cid)).text
    assert (mail("hr"), "report 360 csv") in exports(env)


def test_no_file_for_somebody_acting_as_the_reader(env):  # noqa: F811
    cid, _, _ = opened(env, FILES)
    acting = act(admin(env), "ann")
    for path in ("/export.csv", "/print"):
        assert acting.get(url(cid) + path).status_code == 403
    stop(acting)
    assert post(act(acting, "mgr"), f"/app/report-files/{cid}", kind="csv").status_code == 403
    assert exports(env) == []


@pytest.mark.parametrize("level", ["view", "share"])
def test_below_the_export_level_the_switch_makes_no_file(env, level):  # noqa: F811
    cid, people, _ = opened(env, FILES, level=level)
    for who in ("ann", "mgr", "hr"):
        assert people[who].get(url(cid) + "/export.csv").status_code == 403, who
    assert post(people["mgr"], f"/app/report-files/{cid}", kind="csv").status_code == 403
    assert exports(env) == []


def test_several_reports_in_one_file(env):  # noqa: F811
    cid, people, _ = opened(env, FILES)
    for who in ("mgr", "hr"):
        page = people[who].get("/app/reports").text
        assert 'id="file-list"' in page, who
        form = page.split('id="file-list"')[1].split("</form>")[0]
        keys = [part.split('"')[0] for part in form.split('name="reviewee" value="')[1:]]
        assert len(keys) > 1 and "@" not in "".join(keys)
        got = post(people[who], f"/app/report-files/{cid}", kind="csv")
        assert got.status_code == 200 and "@" not in got.headers["content-disposition"]
        rows = read_csv(got)
        assert sum(r[:1] == ["Звіт"] for r in rows) == len(keys)
        names = [r[1] for r in rows if r[:1] == ["Звіт"]]
        assert names == sorted(names, key=str.casefold)  # by name, never by score
        assert (NO_SUMMARY in cells(got)) == (who == "mgr") and ("Колеги" in cells(got)) == (who == "mgr")
        one = post(people[who], f"/app/report-files/{cid}", kind="csv", reviewee=keys[0])
        assert sum(r[:1] == ["Звіт"] for r in read_csv(one)) == 1
        printed = post(people[who], f"/app/report-files/{cid}", kind="print")
        assert printed.status_code == 200 and printed.text.count('class="file-report"') == len(keys)
        assert post(people[who], f"/app/report-files/{cid}", kind="csv", reviewee="nobody").status_code == 403
    # one report only (the person's own, or nothing): no list
    for who in ("ann", "bob", "eve", "adm"):
        assert 'id="file-list"' not in people[who].get("/app/reports").text, who
        assert post(people[who], f"/app/report-files/{cid}", kind="csv").status_code == 403, who


def test_no_list_until_every_report_is_open(env):  # noqa: F811
    cid, people, _ = opened(env, FILES, release_all=False)
    for who in ("mgr", "hr"):
        assert 'id="file-list"' not in people[who].get("/app/reports").text
        assert post(people[who], f"/app/report-files/{cid}", kind="csv").status_code == 403


def test_hr_reads_an_opened_report_in_full_until_the_access_ends(env):  # noqa: F811
    cid, people, _ = opened(env, FILES, HR_FULL, SUMMARY)  # summaries_for_hr stays off
    mine = people["ann"].get(url(cid)).text
    assert "разом з узагальненнями коментарів" in mine and "Збережений файл залишиться" in mine
    assert "competency-summary" not in people["hr"].get(url(cid)).text  # not opened: nothing changes
    assert code(give(people["ann"], cid)) == "ok"
    share = number(env)
    assert "competency-summary" not in people["hr"].get(url(cid)).text  # the scores page stays the scores page
    page = people["hr"].get(f"/app/own-shared/{share}").text
    assert "competency-summary" in page and f"/app/own-shared/{share}/export.csv" in page
    assert 'class="noexport"' not in page and "data-print" not in page and 'id="trend"' not in page
    got = people["hr"].get(f"/app/own-shared/{share}/export.csv")
    assert got.status_code == 200 and NO_SUMMARY in cells(got) and "zzLOOSE" in " ".join(cells(got))
    assert people["hr"].get(f"/app/own-shared/{share}/print").status_code == 200
    for who in ("ann", *OTHERS):
        assert people[who].get(f"/app/own-shared/{share}/export.csv").status_code == 403, who
    made = people["ann"].get(url(cid)).text.split('id="files-made"')[1]
    assert made.split("</table>")[0].count("<tr><td>") == 2
    assert post(people["ann"], f"{url(cid)}/own-share/{share}/withdraw").status_code == 303
    for path in ("", "/export.csv", "/print"):
        assert people["hr"].get(f"/app/own-shared/{share}{path}").status_code == 403, path


def test_the_manager_the_report_is_opened_to_gets_neither_comments_nor_a_file(env):  # noqa: F811
    cid, people, _ = opened(env, FILES, HR_FULL, chosen={**DIRECT, "ann": (False, ())}, release_all=False)
    assert code(give(people["ann"], cid, "mgr")) == "ok"
    share = number(env)
    page = people["mgr"].get(f"/app/own-shared/{share}").text
    assert "competency-summary" not in page and "/export.csv" not in page
    assert people["mgr"].get(f"/app/own-shared/{share}/export.csv").status_code == 403


def test_without_the_files_rule_hr_reads_the_comments_and_makes_no_file(env):  # noqa: F811
    hr_right(env, "boss")
    cid, people, _ = opened(env, HR_FULL, SUMMARY, viewers=("hr", "boss"), protected=("ann",), release_all=False)
    assert code(give(people["ann"], cid)) == "protected"  # HR never reads a protected report, with any switch
    cid2, people2, _ = opened(env, HR_FULL, SUMMARY, release_all=False)
    assert code(give(people2["ann"], cid2)) == "ok"
    share = number(env)
    page = people2["hr"].get(f"/app/own-shared/{share}").text
    assert "competency-summary" in page and "/export.csv" not in page and 'class="noexport"' in page
    assert people2["hr"].get(f"/app/own-shared/{share}/export.csv").status_code == 403


def test_the_people_who_answer_are_told_before_they_write(env):  # noqa: F811
    switch(env, FILES, HR_FULL, SUMMARY)
    cid = draft(env)
    choose(env, cid)
    env.db.execute("UPDATE cycle SET status = 'launched', launched_at = now() WHERE id = %s", (cid,))
    with env.db.transaction():  # the lists are frozen at launch: the owner of a test database may still approve
        env.db.execute("SET LOCAL session_replication_role = replica")
        env.db.execute("UPDATE participant SET approved = true WHERE cycle_id = %s", (cid,))
    switch(env)  # turned off later: what this cycle promised stays
    review = answer_form.get_review(env.db, mail("mgr"), cid, mail("ann"), "manager")
    assert review, env.db.execute("SELECT c.status, p.reviewer, p.approved FROM participant p JOIN cycle c ON c.id = p.cycle_id WHERE c.id = %s AND p.reviewee = %s", (cid, mail("ann"))).fetchall()
    assert review["hr_full_report"] is True and review["files_within_rights"] is True
    note = templates.env.get_template("answer_form/_summary_note.html")
    text = note.render(questions=[{"has_comment": True}], review=review)
    assert "сама відкриє звіт фахівцю HR" in text and "файлом або надрукувати" in text
    off = note.render(questions=[{"has_comment": True}], review={**review, "hr_full_report": False,
                                                                  "files_within_rights": False})
    assert "фахівцю HR" not in off and "файлом" not in off
    assert "разом з узагальненнями" in answer_form.r4_readers(hr_full=True)["opens"]
    assert "разом з узагальненнями" not in answer_form.r4_readers()["opens"]


def test_the_full_report_without_the_summaries_rule_opens_no_comment(env):  # noqa: F811
    cid, people, _ = opened(env, FILES, HR_FULL, release_all=False)
    assert "разом з узагальненнями" not in people["ann"].get(url(cid)).text
    assert code(give(people["ann"], cid)) == "ok"
    share = number(env)
    page = people["hr"].get(f"/app/own-shared/{share}").text
    assert "competency-summary" not in page and "Ви бачите оцінки, без коментарів." in page
    assert NO_SUMMARY not in cells(people["hr"].get(f"/app/own-shared/{share}/export.csv"))
