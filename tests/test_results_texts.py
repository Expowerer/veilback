"""Small texts of the results screens and the form: not anonymous (self, only manager), foreign account, legend, thresholds, support line."""
import contextlib
import dataclasses

import pytest
from fastapi.testclient import TestClient
from psycopg.rows import dict_row

from older_cycle import older_rules
from test_surveys_answer_form import client, review, setting  # noqa: F401  (fixtures)
from veilback.web import repo_calibrate
from veilback.web.screens import answer_form, heatmap, results
from test_pulse_migrations import ADMIN_URL, admin, as_role, cycle, dbname  # noqa: F401  (fixtures and seeds)
from veilback.web.screens.shell import templates
from veilback.web.settings import load_settings
from veilback.web.web import create_app
from sealed import sealed
from test_surveys_cycle_setup import FakeRepo
from test_surveys_web_shell import SETTINGS, FakeMsal

needs_db = pytest.mark.skipif(not ADMIN_URL, reason="VEILBACK_TEST_PG_ADMIN_URL not set (needs a scratch Postgres)")


def page(client, setting, monkeypatch, role, managers):  # noqa: F811
    setting["review"] = dict(review(), role=role, manager_count=managers)
    monkeypatch.setattr(answer_form, "list_assignments", lambda conn, email: [
        {"cycle_id": setting["review"]["cycle_id"], "reviewee": "bob@x.test", "role": role}])
    url = f"/app/reviews/a/{answer_form.assignment_handle(setting['review']['cycle_id'], role, 'bob@x.test')}"
    return client.get(url).text


@pytest.mark.parametrize("role, managers, named", [("self", 1, True), ("manager", 1, True), ("manager", 2, False),
                                                   ("peer", 1, False)])
def test_self_and_an_only_manager_are_told_the_answer_is_not_anonymous(client, setting, monkeypatch, role, managers, named):  # noqa: F811
    html = page(client, setting, monkeypatch, role, managers)
    assert (("Ваша самооцінка не анонімна" if role == "self" else "Ваша відповідь не анонімна:") in html) is named
    assert ("Надіслати анонімно</button>" in html) is not named


def test_the_printed_thresholds_and_legend_match_the_rules():
    assert [heatmap.result_band(v) for v in (4.0, 3.9, 3.5, 3.4)] == ["high", "mid", "mid", "low"]
    assert [heatmap.heat_class(v) for v in (3.3, 3.4, 3.6, 3.7, 3.8, 3.9, 4.2, 4.3)] == [
        "h1", "h2", "h2", "h3", "h3", "h4", "h4", "h5"]
    source = templates.env.loader.get_source(templates.env, "heatmap.html")[0]
    assert 'id="legend"' in source and "високий від 4,0, середній від 3,5" in source


def test_the_support_line_is_on_pages_and_error_pages_only_when_set():
    for contact, response in (("help@x.test", "1 день"), ("", "")):
        settings = dataclasses.replace(SETTINGS, support_contact=contact, support_response=response)
        c = TestClient(create_app(settings, connect=contextlib.nullcontext, repo=FakeRepo(), msal_app=FakeMsal()),
                       base_url="https://surveys.test", follow_redirects=False)
        landing = c.get("/app/").text
        missing = c.get("/app/no-such-page", headers={"accept": "text/html"}).text
        for html in (landing, missing):
            assert ("help@x.test" in html and "1 день" in html) is bool(contact)
        assert ('id="support-error"' in missing) is bool(contact)


def test_the_support_settings_come_from_the_environment():
    env = {"SURVEYS_WEB_DATABASE_URL": "dbname=x", "SURVEYS_ENTRA_CLIENT_ID": "i", "SURVEYS_ENTRA_TENANT_ID": "00000000-0000-0000-0000-000000000000",
           "SURVEYS_ENTRA_CLIENT_SECRET": "s", "SURVEYS_SESSION_SECRET": "k" * 40, "SURVEYS_BASE_URL": "https://surveys.test",
           "SURVEYS_SUPPORT_CONTACT": " help@x.test ", "SURVEYS_SUPPORT_RESPONSE": "1 day"}
    s = load_settings(env)
    assert (s.support_contact, s.support_response) == ("help@x.test", "1 day")


@needs_db
def test_the_database_stamps_the_time_and_keeps_the_name_with_the_calibration(admin, as_role):  # noqa: F811
    with older_rules(admin):  # a cycle under the new rules has no calibration at all
        cid = cycle(admin, kind="360", status="closed")
        admin.execute("INSERT INTO report (cycle_id, reviewee, payload) VALUES (%s, 'a@x.test', %s)",
                      (cid, sealed(admin, cid, "a@x.test", {})))
        q = "SELECT calibrated_by, calibrated_at FROM report WHERE cycle_id = %s"
        with as_role("surveys_web") as web:
            web.execute("UPDATE report SET calibrated = %s, calibration_reason = %s, calibrated_by = 'hr@x.test' WHERE cycle_id = %s",
                        (sealed(admin, cid, "a@x.test", 4, "calibrated"),
                         sealed(admin, cid, "a@x.test", "r", "calibration_reason"), cid))
            first = admin.execute(q, (cid,)).fetchone()
            assert first[0] == "hr@x.test" and first[1] is not None
            web.execute("UPDATE report SET calibrated_by = 'other@x.test' WHERE cycle_id = %s", (cid,))
            assert admin.execute(q, (cid,)).fetchone() == first


@needs_db
def test_the_changed_queries_run_as_the_web_role(admin, as_role):  # noqa: F811
    with older_rules(admin):  # a cycle under the new rules has no calibration at all
        cid = cycle(admin, kind="360")
        admin.execute("INSERT INTO participant (cycle_id, reviewee, reviewer, role, approved) "
                      "VALUES (%s, 'a@x.test', 'm@x.test', 'manager', true)", (cid,))
        admin.execute("UPDATE cycle SET status = 'launched' WHERE id = %s", (cid,))
        with as_role("surveys_web") as web:
            web.row_factory = dict_row
            assert answer_form.get_review(web, "m@x.test", cid, "a@x.test", "manager")["manager_count"] == 1
            admin.execute("UPDATE cycle SET status = 'closed' WHERE id = %s", (cid,))
            admin.execute("INSERT INTO report (cycle_id, reviewee, payload) VALUES (%s, 'a@x.test', %s)",
                          (cid, sealed(admin, cid, "a@x.test", {})))
            assert repo_calibrate.save_calibration(web, cid, "hr@x.test", [("a@x.test", 4, "r")]) == 1
            (row,) = results.load(web, cid)[1]
            assert row["calibrated_by"] == "hr@x.test" and row["calibrated_at"] is not None
