"""Choosing who takes part, and a full run by three people (0.1.6, lane «people»): the pure outlook words, and on a real
Postgres the generation rules, the removals, the real-mode refusal, and the whole scenario through the HTTP routes. The
database tests need VEILBACK_TEST_PG_ADMIN_URL (skipped without it). Synthetic people only."""
import base64
import contextlib
import dataclasses
import json
import random
import re
import threading
import time
import types

import psycopg
import pytest
import uvicorn
from fastapi.testclient import TestClient
from psycopg.rows import dict_row

from older_cycle import decided, older_rules
from veilback.core import blind_ballot, people
from veilback.core.answer_schema import SALT_BYTES, SCHEMA_VERSION, pad_plaintext
from veilback.core.hpke import encrypt_answer
from veilback.jobs import aggregate_destroy, unlock_worker
from veilback.web import dev_fake_fill, repo_cycles, repo_people, repo_web
from veilback.web.screens import answer_form, launch as launch_screen
from veilback.web.web import create_app
from sealed import opened
from test_surveys_testkeys import ADMIN_URL, MASTER, conns, db, dbname  # noqa: F401  (fixtures)
from test_surveys_testkeys_walk import relay_for
from test_surveys_web_shell import SETTINGS, FakeMsal, sign_in

Y, O, N = "y@x.test", "o@x.test", "n@x.test"  # Y runs the cycle, O and N are plain employees
NAMES = {Y: "Ярина Приклад", O: "Остап Приклад", N: "Надія Приклад"}
C = [f"c{i:03}@x.test" for i in range(197)]  # 200 people in all


def seed(admin):
    """A directory of 200: Y manages O and N, c000 reports to O, departments of the rest rotate."""
    managers = {O: Y, N: Y, C[0]: O}
    departments = {C[1]: "Дизайн", C[2]: "Дизайн"}
    for email in [Y, O, N, *C]:
        admin.execute("INSERT INTO directory (work_email, display_name, person_key, manager_email, department) "
                      "VALUES (%s, %s, %s, %s, %s)", (email, NAMES.get(email, "Колега " + email[1:4]), "pk-" + email,
                                                      managers.get(email), departments.get(email, "Розробка")))
    # the dev gate lets in only people with some surveys_* grant: O and N need one to sign in on dev (ninebox opens nothing)
    for email, scopes in {Y: ("surveys_admin", "surveys_hr"), O: ("surveys_ninebox",), N: ("surveys_ninebox",)}.items():
        for scope in scopes:
            admin.execute("INSERT INTO directory_grant (email, scope, person_key) VALUES (%s, %s, %s)", (email, scope, "pk-" + email))
    for kind in ("directory", "grants"):
        admin.execute("INSERT INTO sync_status (sync_type, last_success_at) VALUES (%s, now()) "
                      "ON CONFLICT (sync_type) DO UPDATE SET last_success_at = now()", (kind,))


@pytest.fixture
def clean(conns):  # noqa: F811
    """The module database with an empty directory (cycles stay; each test makes its own)."""
    admin = conns[0]
    with admin.transaction():
        admin.execute("SET LOCAL session_replication_role = replica")
        for table in ("directory", "directory_grant"):
            admin.execute(f"DELETE FROM {table}")
    seed(admin)
    return conns


def parts(admin, cid):
    return {tuple(r) for r in admin.execute(
        "SELECT reviewee, reviewer, role FROM participant WHERE cycle_id = %s", (cid,)).fetchall()}


def draft(admin, name="TEST people"):
    return admin.execute("INSERT INTO cycle (name) VALUES (%s) RETURNING id", (name,)).fetchone()[0]


def test_the_outlook_follows_the_thresholds():
    row = lambda reviewee, reviewer, role, approved=True: {  # noqa: E731
        "reviewee": reviewee, "reviewee_name": reviewee, "reviewer": reviewer, "reviewer_name": reviewer,
        "role": role, "approved": approved}
    out = people.build([row("a", "a", "self"), row("a", "b", "manager"), row("a", "c", "peer"), row("a", "d", "peer"),
                        row("a", "e", "peer", approved=False), *[row("a", r, "report") for r in "fgh"],
                        row("z", "a", "peer")])  # z has no self row: not a reviewed person
    assert (out["count"], out["forms"], out["answering"]) == (1, 8, 7)
    text = {g["group"]: g["text"] for g in out["people"][0]["groups"]}
    assert text["manager"].startswith("покажеться") and text["self"].startswith("покажеться")
    assert text["peer"] == "буде приховано: призначено 2, потрібно щонайменше 3"
    assert text["report"] == "покажеться, якщо відповість щонайменше 3 із 3"
    assert people.group_outlook("peer", 0)[1].startswith("немає")
    assert people.group_outlook("peer", 4, 2) == (
        "warn", "буде приховано: призначено 4, потрібно щонайменше 5 (запрошених з-поза компанії: 2, тому поріг 3 + 2)")
    assert people.group_outlook("peer", 5, 2)[0] == "ok"


@db
def test_generation_for_chosen_people_adds_nobody_twice_and_keeps_manual_changes(clean):
    admin, web, _ = clean
    cid = draft(admin)
    gen = lambda chosen=None: repo_cycles.generate_participants(web, cid, Y, chosen)  # noqa: E731
    assert gen([O.upper()]) == {"self": 1, "manager": 1, "report": 1}
    assert parts(admin, cid) == {(O, O, "self"), (O, Y, "manager"), (O, C[0], "report")}  # nothing about Y or c000
    assert gen([O]) == {"self": 0, "manager": 0, "report": 0}

    assert repo_cycles.set_manager(web, cid, O, C[5], Y) == "ok"  # c005 is not reviewed: no report row about them
    assert parts(admin, cid) == {(O, O, "self"), (O, C[5], "manager"), (O, C[0], "report")}
    assert gen([Y]) == {"self": 1, "manager": 0, "report": 1}  # N reports to Y; O's manager was changed away from Y
    assert (Y, N, "report") in parts(admin, cid) and (Y, O, "report") not in parts(admin, cid)

    assert repo_cycles.set_manager(web, cid, O, "", Y) == "ok"
    assert repo_people.remove_reviewer(web, cid, O, C[0], "report", Y) == "ok"
    before = parts(admin, cid)
    gen([O, Y])
    assert parts(admin, cid) == before  # the removed manager and reviewer do not come back
    assert gen()["self"] == 198  # everyone stays possible
    after = parts(admin, cid)
    # no manager for O again; c000 is new as a reviewed person, so both sides of their relation to O are made
    assert {p for p in after if p[0] == O and p[2] in ("manager", "report")} == {(O, C[0], "report")}


@db
def test_removal_is_draft_only_in_the_statement_itself(clean, monkeypatch):
    admin, web, _ = clean
    cid = draft(admin)
    repo_cycles.generate_participants(web, cid, Y, [O, N])
    assert repo_people.remove_reviewer(web, cid, O, Y, "manager", Y) == "ok"
    assert repo_people.remove_reviewer(web, cid, O, O, "self", Y) == "no_row"  # self goes only with the person
    assert repo_people.remove_person(web, cid, Y, Y) == "no_person"
    admin.execute("INSERT INTO participant (cycle_id, reviewee, reviewer, role, approved) VALUES (%s, %s, %s, 'peer', false)",
                  (cid, N, C[3]))
    admin.execute("UPDATE cycle SET status = 'launched' WHERE id = %s", (cid,))
    before = parts(admin, cid)
    assert repo_people.remove_person(web, cid, N, Y) == "not_draft"
    assert repo_people.remove_reviewer(web, cid, N, C[3], "peer", Y) == "not_draft"
    monkeypatch.setattr(repo_people, "_is_draft", lambda conn, cid: True)  # even past the status check
    assert repo_people.remove_person(web, cid, N, Y) == "no_person"
    assert repo_people.remove_reviewer(web, cid, N, C[3], "peer", Y) == "no_row"
    assert parts(admin, cid) == before


def app_on(dbname, **settings):  # noqa: F811
    """The whole web app on the real tables as surveys_web (a connection per request); only the account binding is faked."""
    dsn = psycopg.conninfo.make_conninfo(ADMIN_URL, dbname=dbname, options="-c role=surveys_web")
    repo = types.SimpleNamespace(**{**vars(repo_web),
                                    "bind_identity": lambda conn, tenant, account, email: repo_web.get_person(conn, email),
                                    "identity_email": lambda conn, tenant, account: account.removeprefix("oid-")})
    msal = FakeMsal()
    app = create_app(dataclasses.replace(SETTINGS, **settings), msal_app=msal, repo=repo, master_key=MASTER,
                     connect=lambda: psycopg.connect(dsn, autocommit=True, row_factory=dict_row))
    app.state.fake_msal = msal
    return app


def signed(app, email):
    c = TestClient(app, base_url="https://surveys.test", follow_redirects=False)
    sign_in(c, app.state.fake_msal, email)
    home = c.get("/app/")
    assert email in home.text
    c.token = home.text.split('name="csrf" value="', 1)[1].split('"', 1)[0]
    return c


def post(client, url, **data):
    return client.post(url, data={"csrf": client.token, **data})


def selected(page) -> str:
    """What is chosen but not yet added, as the next form of this page sends it."""
    assert page.status_code == 200, page.text
    return page.text.split('name="sel" value="', 1)[1].split('"', 1)[0]


@contextlib.contextmanager
def served(app):
    """The relay app over real HTTP on a free local port: the dev fill posts to it the way it does on a server."""
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=0, log_level="warning"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    for _ in range(200):
        if server.started:
            break
        time.sleep(0.05)
    assert server.started
    try:
        yield f"http://127.0.0.1:{server.servers[0].sockets[0].getsockname()[1]}/b/submit"
    finally:
        server.should_exit = True
        thread.join(10)


def answer_own_forms(client, admin, cid, email, relay_url, rng):
    """What the browser does for each of this person's forms: the form page, the keys, a blind ballot, the encrypted
    answer to the relay, the done flag. Returns how many forms."""
    mine = admin.execute("SELECT reviewee, role FROM participant WHERE cycle_id = %s AND reviewer = %s AND approved",
                         (cid, email)).fetchall()
    from cryptography.hazmat.primitives import serialization
    import urllib.request
    for reviewee, role in mine:
        assert client.get(answer_form.form_href(cid, role, reviewee)).status_code == 200
        keys = client.get(f"/app/cycles/{cid}/keys").json()["keys"]
        hpke = base64.b64decode(client.get(f"/app/reviews/{cid}/hpke-key").json()["public_key"])
        pk = serialization.load_der_public_key(base64.b64decode(next(k["public_key"] for k in keys if k["role"] == role)))
        ballot = blind_ballot.blind(pk, blind_ballot.prepare(blind_ballot.ballot_message(str(cid), reviewee, role)),
                                    blind_ballot.ballot_info(str(cid), reviewee, role))
        signed_ballot = client.post(f"/app/cycles/{cid}/ballots", headers={"x-csrf-token": client.token}, content=json.dumps(
            {"reviewee": reviewee, "role": role, "blinded": base64.b64encode(ballot.blinded_msg).decode()}))
        assert signed_ballot.status_code == 200, signed_ballot.text
        sig = blind_ballot.finalize(pk, ballot, base64.b64decode(signed_ballot.text))
        salt = base64.b64encode(rng.randbytes(SALT_BYTES)).decode()
        plain = json.dumps({"v": SCHEMA_VERSION, "reviewee": reviewee, "role": role, "salt": salt, "attempt": 0,
                            "answers": [{"q": "q1", "score": 4}]}).encode()
        body = json.dumps({"cycle_id": str(cid), "reviewee": reviewee, "role": role, "salt": salt,
                           "message": base64.b64encode(ballot.message).decode(), "signature": base64.b64encode(sig).decode(),
                           "ciphertext": base64.b64encode(encrypt_answer(hpke, str(cid), pad_plaintext(plain))).decode()})
        req = urllib.request.Request(relay_url, data=body.encode(), headers={"Content-Type": "application/json"}, method="POST")
        with urllib.request.urlopen(req, timeout=30) as resp:
            assert json.loads(resp.read())["status"] == "stored"
        assert post(client, f"/app/cycles/{cid}/done", reviewee=reviewee, role=role).status_code == 303
    return len(mine)


@db
def test_three_people_run_a_whole_cycle_on_dev(clean, dbname, monkeypatch):  # noqa: F811
    with older_rules(clean[0]):  # no waiting lists: the rules of a cycle launched before 0190
        walk_three_people(clean, dbname, monkeypatch)


def walk_three_people(clean, dbname, monkeypatch):  # noqa: F811
    admin, web, agg = clean
    monkeypatch.setenv("SURVEYS_DEV_TEST_LAUNCH", "1")  # the dev fill asks the process mode
    monkeypatch.setattr(launch_screen, "signer_key_bits", lambda mode, env=None: 1024)  # 2048-bit safe primes take minutes
    app = app_on(dbname, dev_test_launch=True, test_keys=True, test_fill=True)
    y = signed(app, Y)

    # setup: the cycle, one question, the chosen people
    cid = post(y, "/app/admin/cycles", name="Пробний цикл").headers["location"].rsplit("/", 1)[1]
    assert post(y, f"/app/admin/cycles/{cid}", name="Пробний цикл", q_text="Як працюється разом?",
                action="save").status_code == 303
    setup = y.get(f"/app/admin/cycles/{cid}").text
    assert "Кого оцінюємо?" in setup
    url = f"/app/admin/cycles/{cid}/people"
    found = post(y, url, action="search", q="Приклад").text
    assert all(f'name="person" value="{e}"' in found for e in (Y, O, N)) and f'name="person" value="{C[0]}"' not in found
    sel = selected(post(y, url, action="named", person=[O, N]))
    sel = selected(post(y, url, action="departments", department="Дизайн", sel=sel))
    assert post(y, url, action="commit", sel=sel).headers["location"].endswith("m=added&n=4")
    ask = post(y, url, action="remove_person", reviewee=C[1])
    assert 'id="confirm-remove"' in ask.text and (C[1], C[1], "self") in parts(admin, cid)  # nothing on the first press
    for email in (C[1], C[2]):
        assert post(y, url, action="remove_person", reviewee=email, confirm="1").headers["location"].endswith("m=removed")

    # peers: the other plain employee, then three directory colleagues each
    assert post(y, "/app/nominate/add", cycle=cid, reviewee=O, colleague=NAMES[N]).status_code == 303
    assert post(y, "/app/nominate/add", cycle=cid, reviewee=N, colleague=NAMES[O]).status_code == 303
    for reviewee, colleagues in ((O, C[10:13]), (N, C[13:16])):
        for colleague in colleagues:
            r = post(y, f"/app/admin/cycles/{cid}/guest", reviewee=reviewee, reviewer=colleague)
            assert r.headers["location"].endswith("p=guest"), r.headers["location"]
    assert post(y, f"/app/admin/cycles/{cid}/guest", reviewee=O, reviewer=C[16]).status_code == 303
    post(y, url, action="remove_reviewer", reviewee=O, reviewer=C[16], role="peer", confirm="1")
    assert (O, C[16], "peer") not in parts(admin, cid)

    shown = y.get(url).text
    assert "Оцінюваних: 2" in shown and "покажеться, якщо відповість щонайменше 3 із 4" in shown
    assert "буде приховано: призначено 1, потрібно щонайменше 3" in shown  # O has one direct report
    assert url in y.get(f"/app/admin/cycles/{cid}/launch").text

    admin.execute("UPDATE cycle SET closes_at = now() + interval '30 days' WHERE id = %s", (cid,))  # required to launch
    decided(admin, cid)
    with older_rules(admin):  # the reports are read the way a cycle launched before 0190 has it
        assert post(y, f"/app/admin/cycles/{cid}/launch", test_keys="1").status_code == 303
    assert post(y, url, action="named", person=C[20]).status_code == 409
    assert post(y, url, action="remove_person", reviewee=O, confirm="1").status_code == 409
    assert post(y, url, action="remove_reviewer", reviewee=O, reviewer=C[10], role="peer", confirm="1").status_code == 409

    # the three answer their own forms, then Y fills for everybody else
    o, n = signed(app, O), signed(app, N)
    rng = random.Random(7)
    relay_app, batcher, pool = relay_for(dbname, monkeypatch)
    total = admin.execute("SELECT count(*) FROM participant WHERE cycle_id = %s AND approved", (cid,)).fetchone()[0]
    with served(relay_app) as relay_url:
        real = sum(answer_own_forms(c, admin, cid, e, relay_url, rng) for c, e in ((y, Y), (o, O), (n, N)))
        assert real == 6  # Y: 2 as manager; O and N: self + one colleague each
        mine = admin.execute("SELECT reviewer, blinded_hash FROM issuance WHERE cycle_id = %s", (cid,)).fetchall()
        monkeypatch.setenv(dev_fake_fill.ENV_RELAY_URL, relay_url)
        r = post(y, f"/app/admin/progress/{cid}/fake-fill-others")
        assert r.headers["location"].endswith("?fakefill=started")
        for _ in range(600):
            if not dev_fake_fill.is_running(admin.execute("SELECT %s::uuid", (cid,)).fetchone()[0]):
                break
            time.sleep(0.1)
        progress = y.get(f"/app/admin/progress/{cid}").text
        assert f"заповнено форм {total - real}." in progress
        assert "Dev: заповнити за тих, хто не відповідав сам" in progress
        after = admin.execute("SELECT reviewer, blinded_hash FROM issuance WHERE cycle_id = %s", (cid,)).fetchall()
        assert len(after) == total and set(mine) <= set(after)  # one ballot per form; the real ones untouched
        assert post(y, f"/app/admin/cycles/{cid}/close").status_code == 303
        batcher.flush_cycle(str(cid))
    pool.close()

    # results: the existing worker functions (opening without an operator is another lane)
    assert aggregate_destroy.reshuffle(agg, cid) == total
    assert post(y, f"/app/unlock/{cid}/open").status_code == 303
    wid = str(admin.execute("SELECT id FROM unlock_window WHERE cycle_id = %s", (cid,)).fetchone()[0])
    priv, _ = unlock_worker.start(agg, wid, "test-image")
    assert post(y, f"/app/unlock/{cid}/test-keys").status_code == 303
    # the job reads the process mode as well: on dev it insists on its own DSN naming `surveys_dev`, here it is a scratch database
    monkeypatch.delenv("SURVEYS_DEV_TEST_LAUNCH")
    monkeypatch.setenv("SURVEYS_TEST_MODE", "1")
    assert unlock_worker.poll_once(agg, wid, priv) == "done"
    assert admin.execute("SELECT received, rejected FROM published_counts WHERE cycle_id = %s", (cid,)).fetchone() == (total, 0)
    for email in (O, N):  # 0120: HR reads each report first
        assert y.get(f"/app/reports/{cid}/{email}").status_code == 200
        assert post(y, f"/app/reports/{cid}/{email}/check", action="mark").status_code == 303
    assert post(y, "/app/results/release", cycle=cid, all="1", confirm="1").status_code == 303

    for client, email in ((o, O), (n, N)):
        page = client.get(f"/app/reports/{cid}/{email}")
        assert page.status_code == 200 and NAMES[email] in page.text
        groups = opened(admin, cid, email, admin.execute(
            "SELECT payload FROM report WHERE cycle_id = %s AND reviewee = %s", (cid, email)).fetchone()[0])["total"]["groups"]
        assert groups["self"]["shown"] and groups["manager"]["shown"] and groups["peer"]["shown"]
        assert y.get(f"/app/reports/{cid}/{email}").status_code == 200
    assert o.get(f"/app/reports/{cid}/{N}").status_code == 403
    assert admin.execute("SELECT count(*) FROM report WHERE cycle_id = %s", (cid,)).fetchone()[0] == 2
    actions = [r[0] for r in admin.execute("SELECT detail FROM cycle_audit WHERE cycle_id = %s", (cid,)).fetchall()]
    assert any("reviewed person removed" in d for d in actions) and any("reviewer removed (peer)" in d for d in actions)


# ---- the step as one flow (0.1.6 «people-2») ----

def person(email, name, manager=None, department=""):
    return {"email": email, "name": name, "manager": manager, "department": department}


def test_a_block_is_a_whole_manager_branch_and_a_loop_ends():
    d = [person("a", "A", "c"), person("b", "B", "a"), person("c", "C", "b"), person("d", "D", "b"),
         person("e", "E", "e"), person("f", "F", "nobody")]  # a, b, c form a loop
    assert people.block(d, "a", False) == ["b", "c", "d"]
    assert people.block(d, "a", True) == ["a", "b", "c", "d"]
    assert people.block(d, "e", False) == [] and people.block(d, "nobody", True) == []
    assert {h["email"]: h["below"] for h in people.heads(d)} == {"a": 3, "b": 3, "c": 3}


def test_a_pasted_list_matches_whole_names_and_addresses_and_never_guesses():
    d = [person("a@x.test", "Марʼяна Приклад"), person("b@x.test", "Іван Двійник"), person("c@x.test", "Іван Двійник"),
         person("d@x.test", "Петро Приклад")]
    found, unknown, ambiguous = people.match_list(
        d, "A@X.test\n  мар'яна   приклад , Петро\nІван Двійник; Petro <d@x.test>\nzz@x.test\n\n")
    assert found == ["a@x.test", "d@x.test"]
    assert unknown == ["Петро", "zz@x.test"]  # a first name alone is not a match
    assert [(a["line"], [p["email"] for p in a["people"]]) for a in ambiguous] == [("Іван Двійник", ["b@x.test", "c@x.test"])]


def test_the_table_marks_groups_below_the_threshold():
    row = lambda reviewee, reviewer, role: {"reviewee": reviewee, "reviewee_name": reviewee, "reviewer": reviewer,  # noqa: E731
                                            "reviewer_name": reviewer, "role": role, "approved": True}
    d = [person("a", "a", "m"), person("m", "m"), person("z", "z")]
    rows = [row("a", "a", "self"), row("a", "m", "manager"), row("a", "p", "report"), row("z", "z", "self"),
            row("z", "m", "manager"), *[row("z", r, "peer") for r in "pqr"]]
    a, z = people.table(d, rows)["people"]
    assert (a["reports"], a["reports_low"], a["peers"], a["peers_low"], a["changed"]) == (1, True, 0, True, False)
    assert (z["reports_low"], z["peers"], z["peers_low"], z["changed"]) == (False, 3, False, True)


def reviewees(admin, cid):
    return {e for e, _, role in parts(admin, cid) if role == "self"}


@db
def test_blocks_departments_and_a_list_add_up_and_only_the_button_adds(clean, dbname):  # noqa: F811
    admin = clean[0]
    cid = draft(admin)
    y = signed(app_on(dbname), Y)  # settings of a server in real mode: choosing people touches no answer
    url = f"/app/admin/cycles/{cid}/people"
    page = y.get(url)
    assert page.status_code == 200 and "Кого оцінюємо?" in page.text
    assert f'<option value="{O}">{NAMES[O]} · 1 під керівництвом</option>' in page.text  # the count before adding
    assert re.search(r'value="Дизайн"[^>]*> <span>Дизайн</span> <span class="muted">2<', page.text)

    sel = selected(post(y, url, action="block", head=Y, with_head="1", op="add"))  # Y, O, N and c000 under O
    assert set(sel.split()) == {Y, O, N, C[0]}
    sel = selected(post(y, url, action="departments", department="Дизайн", sel=sel))
    sel = selected(post(y, url, action="list", text=f"{C[5]}, Колега 006\nНемає Такого", sel=sel, op="add"))
    last = post(y, url, action="block", head=O, op="del", sel=sel)  # without the head: only c000 goes
    assert set(selected(last).split()) == {Y, O, N, C[1], C[2], C[5], C[6]}
    assert 'Буде додано: <span id="to-add">7</span> людей' in last.text
    sel = selected(post(y, url, unpick=C[6], sel=selected(last)))
    missed = post(y, url, action="list", text="Немає Такого", sel=sel, op="add")
    assert "<li>Немає Такого</li>" in missed.text
    assert not parts(admin, cid)  # nothing is written until «Додати до циклу»

    r = post(y, url, action="commit", sel=sel)
    assert r.headers["location"].endswith("m=added&n=6")
    assert reviewees(admin, cid) == {Y, O, N, C[1], C[2], C[5]}
    assert "Додано людей на оцінювання: 6." in y.get(r.headers["location"]).text

    # the whole company on top of chosen people asks first, with the numbers
    sel = selected(post(y, url, action="everyone", op="add"))
    ask = post(y, url, action="commit", sel=sel, everyone="1")
    assert 'id="confirm-remove"' in ask.text and "вже обрано людей: 6" in ask.text and "разом 200" in ask.text
    assert len(reviewees(admin, cid)) == 6
    assert post(y, url, action="commit", sel=sel, everyone="1", confirm="1").headers["location"].endswith("n=194")

    # the table: a filter, one reviewer, one manager, the ticked rows, all of them
    shown = post(y, url, action="table", tq="приклад", tdep="*").text
    assert shown.count('name="tick"') == 3 and "Показано 3 з 200" in shown
    assert post(y, url, action="table", tdep="Дизайн").text.count('name="tick"') == 2
    assert f'name="save_manager" value="{O}"' in post(y, url, edit=O).text
    assert post(y, url, save_manager=O, manager=N).headers["location"].endswith("?p=ok")
    assert (O, N, "manager") in parts(admin, cid)
    ask = post(y, url, drop=f"manager {O} {N}")
    assert 'id="confirm-remove"' in ask.text and (O, N, "manager") in parts(admin, cid)
    post(y, url, action="remove_reviewer", role="manager", reviewee=O, reviewer=N, confirm="1")
    assert (O, N, "manager") not in parts(admin, cid)

    ask = post(y, url, action="remove_selected", tick=[C[1], C[2]])
    assert "Людей: 2" in ask.text and len(reviewees(admin, cid)) == 200
    done = post(y, url, action="remove_selected", ticks=f"{C[1]} {C[2]}", confirm="1")
    assert done.headers["location"].endswith("m=removed_many&n=2") and len(reviewees(admin, cid)) == 198
    assert "Нікого не позначено." in post(y, url, action="remove_selected").text
    ask = post(y, url, action="remove_all")
    assert "Людей: 198" in ask.text and len(reviewees(admin, cid)) == 198
    assert post(y, url, action="remove_all", confirm="1").headers["location"].endswith("n=198")
    assert not parts(admin, cid)


@db
def test_only_the_admin_of_a_draft_changes_who_takes_part(clean, dbname):  # noqa: F811
    admin, web, _ = clean
    cid = draft(admin)
    repo_cycles.generate_participants(web, cid, Y, [O, N])
    before = parts(admin, cid)
    app = app_on(dbname, dev_test_launch=True)
    y, o = signed(app, Y), signed(app, O)
    url = f"/app/admin/cycles/{cid}/people"
    changes = ({"action": "commit", "sel": C[3]}, {"action": "remove_all", "confirm": "1"},
               {"action": "remove_selected", "ticks": O, "confirm": "1"}, {"save_manager": O, "manager": N},
               {"action": "remove_person", "reviewee": O, "confirm": "1"}, {"action": "search", "q": "Приклад"})
    assert o.get(url).status_code == 403
    assert all(post(o, url, **data).status_code == 403 for data in changes)
    admin.execute("UPDATE cycle SET status = 'launched' WHERE id = %s", (cid,))
    assert all(post(y, url, **data).status_code == 409 for data in changes)
    shown = y.get(url).text
    assert "Кого оцінюють" in shown and "Додати до циклу" not in shown and 'name="tick"' not in shown
    assert parts(admin, cid) == before
