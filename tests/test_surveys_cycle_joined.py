"""The one cycle page joined with the rules of 0190: every address reached through the frame keeps its own check, the frame
holds no name, the draft counts the open access decision, and what the access page replaces is not on «Налаштування».
Needs VEILBACK_TEST_PG_ADMIN_URL."""
import re

import pytest

from older_cycle import decided
from test_surveys_cycle_manage import cycle
from test_surveys_people import app_on, signed
from test_surveys_testkeys import conns, db, dbname  # noqa: F401  (fixtures)

A, NOBODY, ON_LIST, OFF_LIST = "a@x.test", "nobody@x.test", "hr-on@x.test", "hr-off@x.test"
MANAGER, OTHER, MINE = "boss@x.test", "other@x.test", "mine@x.test"
PEOPLE = ((A, "Анна Оцінювана", None), (NOBODY, "Нікола Сторонній", None), (ON_LIST, "Галина Перелік", "surveys_hr"),
          (OFF_LIST, "Олена Позаперелік", "surveys_hr"), (MANAGER, "Марко Керівник", None),
          (OTHER, "Остап Інший", "surveys_admin"), (MINE, "Мирослава Своя", "surveys_admin"))
# the addresses reached through the frame of a cycle: under the cycle, and the three beside it
UNDER = ("", "/people", "/launch", "/access", "/reports", "/add-people", "/report-blocks", "/administrators", "/copy")
BESIDE = ("/app/admin/manage/{}", "/app/admin/progress/{}", "/app/admin/progress/{}/participation")
FOR_HR = ("/reports", "/app/admin/manage/{}", "/app/admin/progress/{}", "/app/admin/progress/{}/participation")


def key(email):
    return "k-" + email.split("@")[0]


def company(owner):
    owner.execute("DELETE FROM directory_grant")
    owner.execute("DELETE FROM directory")
    for email, name, scope in PEOPLE:
        owner.execute("INSERT INTO directory (work_email, display_name, person_key) VALUES (%s, %s, %s)", (email, name, key(email)))
        if scope:
            owner.execute("INSERT INTO directory_grant (email, scope, person_key) VALUES (%s, %s, %s)", (email, scope, key(email)))
    owner.execute("UPDATE directory SET manager_email = %s WHERE work_email = %s", (MANAGER, A))
    owner.execute("INSERT INTO sync_status (sync_type, last_success_at) VALUES ('directory', now()), ('grants', now()) "
                  "ON CONFLICT (sync_type) DO UPDATE SET last_success_at = now()")


def mine_alone(owner, cid):
    with owner.transaction():
        owner.execute("SET LOCAL session_replication_role = replica")  # the creator of a cycle is fixed
        owner.execute("UPDATE cycle SET created_by = %s WHERE id = %s", (key(MINE), cid))
    owner.execute("INSERT INTO cycle_admin (cycle_id, person_key, owner, added_by) VALUES (%s, %s, true, '')", (cid, key(MINE)))


def draft(owner):
    """A draft of MINE alone, the person reviewed by themself and by their manager, with a deadline."""
    cid, _ = cycle(owner, "draft")
    mine_alone(owner, cid)
    owner.execute("UPDATE cycle SET closes_at = now() + interval '30 days' WHERE id = %s", (cid,))
    owner.execute("INSERT INTO participant VALUES (%s, %s, %s, 'manager', true)", (cid, A, MANAGER))
    return cid


def head(page: str) -> str:
    return page.split('id="cycle-head"', 1)[1].split("</header>", 1)[0]


def links(frame: str) -> list[str]:
    nav = frame.split('class="tabs cycle-tabs"', 1)[1]
    return re.findall(r'<a href="[^"]*"[^>]*>([^<>]+)</a>', nav)


@pytest.fixture
def seeded(conns):  # noqa: F811
    company(conns[0])
    return conns[0]


def walk(app, who, cid):
    client = signed(app, who)
    for tail in UNDER:
        yield tail, client.get(f"/app/admin/cycles/{cid}{tail}")
    for path in BESIDE:
        yield path, client.get(path.format(cid))


def assert_no_person(frame, where):
    for email, name, _ in PEOPLE:
        assert email not in frame and name not in frame, (where, name)


@db
@pytest.mark.parametrize("state", ["draft", "launched"])
def test_every_address_of_the_frame_keeps_its_own_check(seeded, dbname, state):  # noqa: F811
    owner = seeded
    cid = draft(owner)
    owner.execute("INSERT INTO cycle_hr_viewer (cycle_id, person_key) VALUES (%s, %s)", (cid, key(ON_LIST)))
    if state == "launched":
        decided(owner, cid)
        owner.execute("INSERT INTO cycle_role_key (cycle_id, role, sign_public_key, sign_fingerprint, sign_private_key_enc) "
                      "VALUES (%s, 'self', 'p', 'f', 'secret'), (%s, 'manager', 'p', 'g', 'secret')", (cid, cid))
        owner.execute("UPDATE cycle SET status = 'launched', launched_at = now() WHERE id = %s", (cid,))
    app = app_on(dbname)

    for who in (NOBODY, MANAGER, A):  # no right: no frame, nothing of the cycle
        for where, r in walk(app, who, cid):
            assert r.status_code in (303, 403, 404) and 'id="cycle-head"' not in r.text, (who, where, r.status_code)
    for where, r in walk(app, OTHER, cid):  # an administrator of another cycle: as if there were no such cycle
        closed = (403,) if where.endswith("participation") else ()  # the HR list alone opens that one, for everybody
        assert r.status_code in (404, *closed), (where, r.status_code)
    assert str(cid) not in signed(app, OTHER).get("/app/admin/cycles").text

    opened = {}
    for who in (ON_LIST, OFF_LIST):
        for where, r in walk(app, who, cid):
            opened[who, where] = r.status_code
            if where not in FOR_HR:
                assert r.status_code in (403, 404), (who, where, r.status_code)
            elif r.status_code == 200 and 'id="cycle-head"' in r.text:
                assert_no_person(head(r.text), (who, where))
                assert set(links(head(r.text))) <= {"Прогрес", "Звіти"}, (who, where, links(head(r.text)))
    part = "/app/admin/progress/{}/participation"
    assert opened[OFF_LIST, part] in (403, 404), opened

    framed = 0
    for where, r in walk(app, MINE, cid):
        if r.status_code == 200 and 'id="cycle-head"' in r.text:
            framed += 1
            assert_no_person(head(r.text).replace(MINE, ""), (MINE, where))
    assert framed >= 6


@db
def test_a_draft_counts_the_access_decision_and_the_access_page_is_in_the_frame(seeded, dbname):  # noqa: F811
    owner = seeded
    cid = draft(owner)
    client = signed(app_on(dbname), MINE)
    rules, access = f"/app/admin/cycles/{cid}?step=s", f"/app/admin/cycles/{cid}/access"

    page = client.get(rules).text
    assert 'data-code="access"' in page and "не вибрано" in page and f'id="to-access" data-needs-saved data-window href="{access}"' in page
    for gone in ('name="manager_report_view"', 'name="hr_sees_comments"'):  # the access page replaces them
        assert gone not in page
    assert 'name="report_access_level"' in page  # download and print are still chosen here
    framed = client.get(access)
    assert framed.status_code == 200 and framed.text.count('id="cycle-head"') == 1
    assert 'class="on" aria-current="page">Налаштування' in head(framed.text) and 'id="next-button"' not in head(framed.text)

    owner.execute("INSERT INTO manager_recipient_choice (cycle_id, reviewee, open_first, open_second) "
                  "VALUES (%s, %s, true, false)", (cid, A))
    assert "чекає на затвердження" in client.get(rules).text
    decided(owner, cid)
    page = client.get(rules).text
    assert '<span class="chip ok">вибрано</span>' in page and 'data-code="access"' not in page

    owner.execute("UPDATE cycle SET closes_at = NULL WHERE id = %s", (cid,))
    page = client.get(rules).text
    assert 'data-code="deadline"' in page and "Без дедлайну цикл не запускається." in page


@db
def test_a_released_cycle_says_nothing_of_the_launch_and_an_older_one_keeps_its_settings(seeded, dbname):  # noqa: F811
    owner = seeded
    cid, _ = cycle(owner, "released")  # launched before 0190
    mine_alone(owner, cid)
    client = signed(app_on(dbname), MINE)
    page = client.get(f"/app/admin/cycles/{cid}?step=s").text
    assert 'name="manager_report_view"' in page and 'name="hr_sees_comments"' in page and 'id="rules-access"' not in page
    assert "Тримачі ключа обираються" not in page and "Ключі тримає система" not in page
    assert "цикл закриває адміністратор" not in page and "приймання відповідей закриється саме" not in page


def test_acting_as_somebody_else_starts_no_trial():
    from veilback.web.screens import act_as
    for path in ("/app/admin/trial", "/app/admin/trial/{cycle_id}/{step}"):
        assert path in act_as.REFUSED and path not in act_as.ALLOWED
