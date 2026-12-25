"""Which blocks a 360 report shows, in which order (migration 0100). The database tests need VEILBACK_TEST_PG_ADMIN_URL."""
import psycopg
import pytest

from veilback.core.report_blocks import BLOCKS, chosen, comments_unread, from_form
from veilback.web import holders, repo_copy, repo_report
from test_surveys_report import SECRET, FakeReports, open_report
from test_surveys_setup015 import client_on_db, draft  # noqa: F401  (fixture)
from test_surveys_testkeys import conns, db, dbname  # noqa: F401  (fixtures)


def test_the_scores_stay_and_the_form_gives_the_order():
    assert chosen(None) == list(BLOCKS) and chosen(["radar"]) == ["scores", "radar"]
    assert from_form({"on_comments": "1", "pos_comments": "1", "on_tips": "1", "pos_tips": "x", "pos_scores": "2"}) \
        == ["comments", "scores", "tips"]
    assert from_form({}) == ["scores"]


def test_a_switched_off_block_is_gone_from_the_page_and_the_order_is_the_chosen_one(monkeypatch):
    install = FakeReports.install

    def with_blocks(self, patch):
        self.row["report_blocks"] = ["tips", "scores"]
        install(self, patch)

    monkeypatch.setattr(FakeReports, "install", with_blocks)
    response = open_report(monkeypatch, "ann@x.test")
    text = response.text
    assert response.status_code == 200 and text.index('id="tips"') < text.index("Порівняння оцінок")
    assert SECRET not in text and 'class="radar"' not in text and 'id="feedback"' not in text
    assert "версія звіту без коментарів" not in text  # the block is off for everyone, not this viewer's right


def test_the_setting_is_the_admins_copied_with_the_cycle_and_locked_after_launch(conns, client_on_db):  # rule: R4
    admin, web, _ = conns
    cid = draft(admin, "TEST blocks")
    url = f"/app/admin/cycles/{cid}/report-blocks"
    assert client_on_db("hr@x.test", {"surveys_hr"}).get(url).status_code == 403
    client = client_on_db("ann@x.test", {"surveys_admin"})
    page = client.get(url)
    assert page.status_code == 200 and 'name="on_radar" value="1"' in page.text
    assert repo_report.set_report_blocks(web, cid, ["comments", "scores"], False)
    assert repo_report.get_block_setting(web, cid)["report_blocks"] == ["comments", "scores"]
    copy = repo_copy.copy_cycle(web, cid, "TEST copy", "none", "hr@x.test", 6, False)
    copied = repo_report.get_block_setting(web, copy["id"])
    assert copied["report_blocks"] == ["comments", "scores"] and copied["ack_enabled"] is False
    with pytest.raises(psycopg.errors.CheckViolation):
        web.execute("UPDATE cycle SET report_blocks = ARRAY['radar'] WHERE id = %s", (cid,))
    with admin.transaction():  # past the launch guards: only the status matters here
        admin.execute("SET LOCAL session_replication_role = replica")
        admin.execute("UPDATE cycle SET status = 'launched' WHERE id = %s", (cid,))
    assert not repo_report.set_report_blocks(web, cid, ["scores"], True)
    with pytest.raises(psycopg.errors.RaiseException, match="report blocks"):
        web.execute("UPDATE cycle SET report_blocks = NULL WHERE id = %s", (cid,))


def test_texts_nobody_will_read_are_warned_about():
    cycle = {"free_text": True, "asks_text": True, "report_blocks": ["scores", "radar"]}
    assert comments_unread(cycle)
    for change in ({"report_blocks": None}, {"report_blocks": ["scores", "comments"]}, {"free_text": False},
                   {"asks_text": False}):
        assert not comments_unread({**cycle, **change})


@db
def test_both_admin_pages_warn_when_comments_are_switched_off(conns, client_on_db, monkeypatch):  # noqa: F811
    monkeypatch.setattr(holders, "admission_refusal", lambda *a: None)  # this deployment may launch it
    admin, web, _ = conns
    cid = admin.execute("INSERT INTO cycle (name, free_text) VALUES ('TEST warn', true) RETURNING id").fetchone()[0]
    admin.execute("INSERT INTO cycle_question (cycle_id, position, question_id, text, has_comment) VALUES (%s, 1, gen_random_uuid(), 'Q?', true)", (cid,))
    c = client_on_db("adm@x.test", {"surveys_admin"})
    paths = [f"/app/admin/cycles/{cid}/report-blocks", f"/app/admin/cycles/{cid}/launch"]
    assert not any('id="comments-unread"' in c.get(p).text for p in paths)
    admin.execute("UPDATE cycle SET report_blocks = ARRAY['scores'] WHERE id = %s", (cid,))
    assert all('id="comments-unread"' in c.get(p).text for p in paths)
