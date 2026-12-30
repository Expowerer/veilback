"""0.1.23, the small points: a deadline typed with digits, one person removed at once with the way back, the job title
instead of location and length of service, the score settings beside the cycles, the folded protected list, the switch of
«all forms» lower down. The database parts need a scratch Postgres (VEILBACK_TEST_PG_ADMIN_URL)."""
import pathlib
from datetime import date

import pytest

from test_surveys_people import C, O, Y, app_on, clean, parts, post, signed  # noqa: F401  (fixtures)
from test_surveys_testkeys import conns, db, dbname  # noqa: F401  (fixtures)
from veilback.core.directory import build_titles
from veilback.jobs.directory_sync import sync_directory
from veilback.web.screens.cycle_setup import closes_raw_of, parse_closes_at

TEMPLATES = pathlib.Path(__file__).resolve().parents[1] / "src/veilback/web/templates"


def text(name):
    return (TEMPLATES / name).read_text(encoding="utf-8")


@pytest.mark.parametrize("typed, moment", [("18:00", "18:00"), ("1800", "18:00"), ("9.30", "09:30"), ("930", "09:30"),
                                           ("18", "18:00"), (" 7 05 ", "07:05")])
def test_a_time_typed_with_digits_is_read(typed, moment):
    assert closes_raw_of({"closes_at": "2030-02-01", "closes_time": typed}) == f"2030-02-01T{moment}"


@pytest.mark.parametrize("day, typed", [("2030-02-01", "25:00"), ("2030-02-01", ""), ("2030-02-01", "noon"), ("", "18:00")])
def test_a_time_or_a_day_that_cannot_be_read_is_refused_not_guessed(day, typed):
    raw = closes_raw_of({"closes_at": day, "closes_time": typed})
    assert raw and parse_closes_at(raw) is None


def test_no_day_and_no_time_is_no_deadline_and_a_whole_moment_is_still_taken():
    assert closes_raw_of({"closes_at": "", "closes_time": " "}) == ""
    assert closes_raw_of({"closes_at": "2030-02-01T18:00"}) == "2030-02-01T18:00"


def test_the_title_comes_from_the_record_of_an_active_person():
    base = {"EmailID": "A@x.test", "Employeestatus": "Active", "Full_Name_EN": "Ann Sample", "Zoho_ID": 1}
    assert build_titles([{**base, "Designation": " Designer "}]) == {"a@x.test": "Designer"}
    assert build_titles([base, {**base, "Employeestatus": "Left", "Designation": "Old"}]) == {}


def test_hr_has_no_switch_of_all_forms_in_the_cycle_settings():
    page = text("cycle_setup/edit.html")
    assert "forms_together" not in page and "rules-sending" not in page

def test_the_protected_list_is_folded_and_the_rule_stays_in_sight():
    card = text("access.html").split('id="access-protected"', 1)[1]
    assert card.index("лише вона та") < card.index('<details id="protected-list"') < card.index("{{ d.name }}")


@db
def test_one_person_is_removed_at_once_and_comes_back_with_one_button(clean, dbname):  # noqa: F811
    admin = clean[0]
    y = signed(app_on(dbname), Y)
    cid = post(y, "/app/admin/cycles", name="Коло").headers["location"].rsplit("/", 1)[1]
    url = f"/app/admin/cycles/{cid}/people"
    post(y, url, action="commit", sel=O)
    before = parts(admin, cid)
    assert (O, O, "self") in before and (O, Y, "manager") in before and (O, C[0], "report") in before

    gone = post(y, url, action="remove_person", reviewee=O)
    assert gone.status_code == 200 and 'id="removed"' in gone.text and 'name="restore_type" value="report"' in gone.text
    assert not [p for p in parts(admin, cid) if p[0] == O]
    back = post(y, url, action="restore", reviewee=O, restore_type=["self", "manager", "report"])
    assert back.headers["location"].endswith("m=added&n=1") and parts(admin, cid) == before

    one = post(y, url, drop=f"manager {O} {Y}")  # one reviewer: at once as well, the same way back
    assert 'id="removed"' in one.text and f'name="save_manager" value="{O}"' in one.text
    assert (O, Y, "manager") not in parts(admin, cid)
    post(y, url, save_manager=O, manager=Y)
    assert parts(admin, cid) == before
    assert post(y, url, action="restore", reviewee="nobody@x.test", restore_type="self").status_code == 400
    ask = post(y, url, action="remove_all")  # many at once is still asked
    assert 'id="confirm-remove"' in ask.text and parts(admin, cid) == before


@db
def test_the_job_title_is_synced_and_shown_instead_of_location_and_service(clean, dbname):  # noqa: F811
    admin = clean[0]
    records = [{"EmailID": e, "Employeestatus": "Active", "Full_Name_EN": name, "Zoho_ID": i, "LocationName": "Lviv",
                "Dateofjoining": "01-Feb-2020", **({"Designation": title} if title else {})}
               for i, (e, name, title) in enumerate([(Y, "Ярина Приклад", "Designer"), (O, "Остап Приклад", "")])]
    from psycopg.rows import dict_row
    admin.row_factory, kept = dict_row, admin.row_factory
    try:
        sync_directory(admin, records, today=date(2030, 1, 1))
    finally:
        admin.row_factory = kept
    stored = dict(admin.execute("SELECT work_email, job_title FROM directory").fetchall())
    assert stored == {Y: "Designer", O: None}
    page = signed(app_on(dbname), Y).get("/app/admin/employees").text
    card = page.split('id="employees"', 1)[1]
    assert "<th>Посада</th>" in card and "<td>Designer</td>" in card
    assert "Локація" not in card and "Стаж" not in card and "Lviv" not in card


@db
def test_the_score_settings_are_reached_from_the_cycles_and_no_longer_from_the_system_page(clean, dbname):  # noqa: F811
    y = signed(app_on(dbname), Y)
    cycles = y.get("/app/admin/cycles").text
    assert 'id="to-scoring" href="/app/admin/scoring"' in cycles
    assert 'action="/app/system/scores"' in y.get("/app/admin/scoring").text
    assert "/app/system/scores" not in y.get("/app/system").text
