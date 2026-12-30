"""The one save of the access page with a whole company under review: one form, a few fields for every person."""
import pytest

from test_surveys_access import draft
from test_surveys_archive import app_of, browsers, post
from test_surveys_assistant import PG, env  # noqa: F401 (env is a fixture)
from test_surveys_save import page_data, stored

pytestmark = pytest.mark.skipif(not PG, reason="VEILBACK_TEST_PG_DSN not set")

MANY = 1000


def test_the_access_page_of_a_thousand_reviewed_people_is_saved(env):  # noqa: F811
    cid = draft(env)
    env.db.execute("INSERT INTO directory (work_email, display_name, person_key, manager_email) "
                   "SELECT 'many-' || i || '@x.test', 'Many ' || i, 'k-many-' || i, "
                   "(SELECT work_email FROM directory WHERE person_key = 'k-mgr') FROM generate_series(1, %s) i", (MANY,))
    env.db.execute("INSERT INTO participant (cycle_id, reviewee, reviewer, role, approved) "
                   "SELECT %s, 'many-' || i || '@x.test', 'many-' || i || '@x.test', 'self', true "
                   "FROM generate_series(1, %s) i", (cid, MANY))
    env.db.execute("INSERT INTO participant (cycle_id, reviewee, reviewer, role, approved) "
                   "SELECT %s, 'many-' || i || '@x.test', (SELECT lower(work_email) FROM directory WHERE person_key = 'k-mgr'), "
                   "'manager', true FROM generate_series(1, %s) i", (cid, MANY))
    adm = browsers(app_of(env), "adm")["adm"]
    path = f"/app/admin/cycles/{cid}/access"
    page = adm.get(path).text
    sent = page_data(page, action="save_managers")
    assert len(sent["row"]) > MANY
    done = post(adm, path, **sent)
    assert done.status_code == 303 and done.headers["location"].endswith("m=ok")
    assert stored(env, cid, "manager_recipient_choice") > MANY
    # and once more with every box ticked: more fields than the framework takes by itself
    again = post(adm, path, **page_data(adm.get(path).text))
    assert again.status_code == 303
