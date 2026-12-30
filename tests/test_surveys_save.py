"""One save per setup page, the launch checklist and the one approval at its end. Real Postgres, the web as
`surveys_web`."""
import json
import re

import pytest

from test_surveys_access import ANN, draft
from test_surveys_access_rights import admin_right, confirmed, owned_by_adm
from test_surveys_archive import app_of, browsers, post
from test_surveys_assistant import PG, REVIEWED, env  # noqa: F401 (env is a fixture)

pytestmark = pytest.mark.skipif(not PG, reason="VEILBACK_TEST_PG_DSN not set")


def ready(env):  # noqa: F811
    cid = draft(env)
    env.db.execute("DELETE FROM cycle_question WHERE cycle_id = %s AND NOT scored", (cid,))  # no form would show it
    env.db.execute("UPDATE cycle SET closes_at = now() + interval '30 days', reviewer_mode = 'admin' WHERE id = %s", (cid,))
    return cid


def unquoted(text: str) -> str:
    return text.replace("&#34;", '"')


def page_data(page: str, **changes) -> dict:
    """What the access form would send with the boxes as the page shows them, `changes` on top (None = unticked)."""
    rows = [unquoted(r) for r in re.findall(r'name="row" value="([^"]*)"', page)]
    hr_was = unquoted(re.search(r'name="hr_was" value="([^"]*)"', page).group(1))
    data = {"action": "save", "row": rows, "hr_was": hr_was}
    for i, raw in enumerate(rows):
        _, first, other, nobody, named = json.loads(raw)
        data |= {key: "1" for key, on in ((f"first_{i}", first), (f"other_{i}", other), (f"nobody_{i}", nobody)) if on}
        if named:
            data[f"named_{i}"] = named
    listed, no_hr = json.loads(hr_was)
    data |= {"viewer": listed, **({"nobody": "1"} if no_hr else {}), **changes}
    return {k: v for k, v in data.items() if v is not None}


def row_of(page: str, reviewee: str) -> int:
    return [json.loads(unquoted(r))[0] for r in re.findall(r'name="row" value="([^"]*)"', page)].index(reviewee)


def stored(env, cid, table):  # noqa: F811
    return env.db.execute(f"SELECT count(*) AS n FROM {table} WHERE cycle_id = %s", (cid,)).fetchone()["n"]


def items(page: str) -> list[str]:
    return re.findall(r'<li data-item="([a-z_]+)">', page)


def test_one_save_keeps_everything_typed_when_one_field_is_refused(env):  # noqa: F811
    cid = ready(env)
    adm = browsers(app_of(env), "adm")["adm"]
    path = f"/app/admin/cycles/{cid}/access"
    page = adm.get(path).text
    ann = row_of(page, ANN)
    bad = post(adm, path, **page_data(page, **{f"first_{ann}": "1", f"nobody_{ann}": "1", "viewer": "k-hr",
                                               "person": "k-eve"}))
    assert bad.status_code == 400 and "Нічого не збережено" in bad.text
    assert re.search(rf'name="first_{ann}"[^>]*><option value="">[^<]*</option><option value="1" selected>', bad.text)
    assert f'name="nobody_{ann}" value="1" checked' in bad.text
    assert re.search(r'value="k-hr" selected>Бачить', bad.text) and 'value="k-eve" checked> <span>Eve' in bad.text
    for table in ("cycle_hr_viewer", "cycle_protected_person", "manager_recipient_choice"):
        assert stored(env, cid, table) == 0, table

    ok = post(adm, path, **page_data(page, **{f"first_{ann}": "1", "viewer": "k-hr", "person": "k-eve"}))
    assert ok.headers["location"].endswith("m=ok")
    assert [stored(env, cid, t) for t in ("cycle_hr_viewer", "cycle_protected_person", "manager_recipient_choice")] == [1, 1, 1]
    assert not confirmed(env, cid)  # saving approves nothing

    everyone = post(adm, path, **page_data(adm.get(path).text, action="save_managers"))
    assert everyone.headers["location"].endswith("m=ok") and stored(env, cid, "manager_recipient_choice") == len(REVIEWED)


def test_a_refused_setup_save_shows_the_error_at_the_field_and_keeps_the_input(env):  # noqa: F811
    cid = ready(env)
    adm = browsers(app_of(env), "adm")["adm"]
    r = post(adm, f"/app/admin/cycles/{cid}", action="save", name="", intro="zzINTRO", reminder_days="soon",
             q_text="Q", q_type="score")
    assert r.status_code == 400
    for name in ("name", "reminder_days"):
        assert f'data-error="{name}"' in r.text
    assert "zzINTRO" in r.text and 'value="soon"' in r.text


def test_the_checklist_lists_every_item_with_its_link_and_one_approval_ends_it(env):  # noqa: F811
    cid = ready(env)
    env.db.execute("UPDATE cycle SET closes_at = NULL WHERE id = %s", (cid,))
    adm = browsers(app_of(env), "adm")["adm"]
    base = f"/app/admin/cycles/{cid}"
    path = base + "/access"
    launch = adm.get(base + "/launch").text
    assert items(launch) == ["deadline", "hr", "undecided", "approval"]
    for href in (f"{base}?step=s#closes_at", f"{path}#access-hr", f"{path}#access-recipients", f"{base}/launch#approval"):
        assert f'href="{href}"' in launch
    assert re.search(r'value="approve"[^>]*disabled', launch)
    setup = adm.get(base).text
    assert "До запуску відкрито пунктів: 4<" in setup and 'data-item="' not in setup
    assert post(adm, path, action="approve", approver="k-exec").headers["location"].endswith("m=unsettled#approval")

    env.db.execute("UPDATE cycle SET closes_at = now() + interval '30 days' WHERE id = %s", (cid,))
    saved = post(adm, path, **page_data(adm.get(path).text, action="save_managers", nobody="1"))
    assert saved.headers["location"].endswith("m=ok")
    launch = adm.get(base + "/launch").text
    assert items(launch) == ["approval"] and not re.search(r'value="approve"[^>]*disabled', launch)
    assert not confirmed(env, cid) and 'id="access-unapproved"' in launch and 'id="access-open"' not in launch  # still required
    for wrong in ("k-adm", ""):  # oneself, nobody
        assert post(adm, path, action="approve", approver=wrong).headers["location"].endswith("m=name#approval")
    assert post(adm, path, action="approve", approver="k-exec").headers["location"].endswith("m=ok#approval")
    assert confirmed(env, cid) and items(adm.get(base + "/launch").text) == []

    # saving the page as it is keeps the approval; a change cancels it and the screens say what
    assert post(adm, path, **page_data(adm.get(path).text)).headers["location"].endswith("m=ok")
    assert confirmed(env, cid)
    changed = post(adm, path, **page_data(adm.get(path).text, nobody=None, viewer="k-hr"))
    assert changed.headers["location"].endswith("m=ok") and not confirmed(env, cid)
    for shown in (adm.get(path).text, adm.get(base + "/launch").text, adm.get(base).text):
        assert "Змінено: список HR (Adm, " in shown


def test_only_an_administrator_of_the_cycle_saves_or_approves(env):  # noqa: F811
    cid = ready(env)
    owned_by_adm(env, cid)
    path = f"/app/admin/cycles/{cid}/access"
    hr = browsers(app_of(env), "hr")["hr"]
    for data in ({"action": "approve", "approver": "k-exec"}, {"action": "save"}):
        assert post(hr, path, **data).status_code == 403
    admin_right(env, "boss")  # an administrator, of other cycles only
    boss = browsers(app_of(env), "boss")["boss"]
    for data in ({"action": "approve", "approver": "k-exec"}, {"action": "save"}):
        assert post(boss, path, **data).status_code == 404
    assert not confirmed(env, cid)
