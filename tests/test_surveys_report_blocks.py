"""Which blocks a 360 report shows, in which order (migration 0100). The database tests need VEILBACK_TEST_PG_ADMIN_URL."""
import psycopg
import pytest

from veilback.core.report_blocks import BLOCKS, chosen, from_form
from veilback.web import repo_copy, repo_report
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
    assert repo_report.set_report_blocks(web, cid, ["comments", "scores"])
    assert repo_report.get_block_setting(web, cid)["report_blocks"] == ["comments", "scores"]
    copy = repo_copy.copy_cycle(web, cid, "TEST copy", "none", "hr@x.test", 6, False)
    assert repo_report.get_block_setting(web, copy["id"])["report_blocks"] == ["comments", "scores"]
    with pytest.raises(psycopg.errors.CheckViolation):
        web.execute("UPDATE cycle SET report_blocks = ARRAY['radar'] WHERE id = %s", (cid,))
    with admin.transaction():  # past the launch guards: only the status matters here
        admin.execute("SET LOCAL session_replication_role = replica")
        admin.execute("UPDATE cycle SET status = 'launched' WHERE id = %s", (cid,))
    assert not repo_report.set_report_blocks(web, cid, ["scores"])
    with pytest.raises(psycopg.errors.RaiseException, match="report blocks"):
        web.execute("UPDATE cycle SET report_blocks = NULL WHERE id = %s", (cid,))
