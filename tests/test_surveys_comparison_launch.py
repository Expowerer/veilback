"""A real launch with comments (migration 0333), in the web and by direct SQL, through the deferred launch check.
Needs VEILBACK_TEST_PG_ADMIN_URL."""
import datetime as dt

import psycopg
import pytest

from test_surveys_real_launch import LAUNCHED, UNTOUCHED, Draft, client_for, connect, shown_error  # noqa: F401
from test_surveys_testkeys import conns, db, dbname  # noqa: F401  (fixtures)
from veilback.web import holders

pytestmark = db


def test_a_real_cycle_with_comments_launches_only_with_the_confirmed_rule(conns, connect):  # noqa: F811
    admin, web, _ = conns
    for email, scopes in (("sys@x.test", ("surveys_admin", "surveys_scores")), ("sec@x.test", ("surveys_security",))):
        admin.execute("INSERT INTO directory (work_email, display_name, person_key) VALUES (%s, %s, %s) "
                      "ON CONFLICT DO NOTHING", (email, email, "pk-" + email))
        for scope in scopes:
            admin.execute("INSERT INTO directory_grant (email, scope, person_key) VALUES (%s, %s, %s) "
                          "ON CONFLICT DO NOTHING", (email, scope, "pk-" + email))
    x, page = Draft(admin), client_for(connect)
    until = dt.date.today() + dt.timedelta(days=200)
    admin.execute("UPDATE cycle SET free_text = true, ai_paraphrase = true, originals_until = %s WHERE id = %s",
                  (until, x.cid))

    def direct():
        with web.transaction():
            web.execute("UPDATE cycle SET status = 'launched', launched_at = now(), real_run = true WHERE id = %s", (x.cid,))

    # the rule off: refused as before
    r = page.post(x.url, data=x.picks())
    assert r.status_code == 409 and shown_error(r) == holders.LAUNCH_CHECK["outside_ai"] and x.row() == UNTOUCHED
    with pytest.raises(psycopg.Error) as e:
        direct()
    assert e.value.diag.message_detail == "outside_ai"
    # on, not confirmed
    for code in ("comments_summary", "comments_compare"):
        web.execute("SELECT rule_switch_set('sys@x.test', %s, true)", (code,))
    assert page.post(x.url, data=x.picks()).status_code == 400 and x.row() == UNTOUCHED
    with pytest.raises(psycopg.Error):
        direct()
    assert x.row()[0] == "draft"
    for code in ("comments_summary", "comments_compare"):
        web.execute("SELECT rule_switch_confirm('sec@x.test', %s, 1, true)", (code,))
    r = page.post(x.url, data=x.picks())
    assert r.status_code == 303 and x.row() == LAUNCHED, shown_error(r)
    assert admin.execute("SELECT kept_until FROM comment_notice(%s)", (x.cid,)).fetchone()[0] == until
    assert admin.execute("SELECT summary_ai_allowed(%s)", (x.cid,)).fetchone()[0]
