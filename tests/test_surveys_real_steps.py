"""A real 360 run, the steps after launch: close, unlock, results, receipts, the jobs and the operator's abandon. The screens run
as `surveys_web` and the jobs as `surveys_aggregate` on a scratch Postgres (VEILBACK_TEST_PG_ADMIN_URL, as in
test_surveys_real_run.py). No screen here knows the launch setting: nothing after launch may depend on it."""
import base64
import hashlib
import json
import types
import uuid

import psycopg
import pytest
from fastapi import FastAPI, HTTPException, Request
from fastapi.testclient import TestClient
from starlette.middleware.sessions import SessionMiddleware

import an_admin
from test_surveys_real_run import Launch
from test_surveys_testkeys import ADMIN_URL, MASTER, close as close_raw, conns, db, dbname, draft  # noqa: F401  (fixtures)
from veilback.core import cycle_kind
from veilback.jobs import aggregate_destroy, lifecycle, unlock_worker
from veilback.web import repo_cycles, repo_unlock
from veilback.web.screens import cycle_setup, pulse, receipt, report_check, results, unlock
from sealed import sealed

ADM, HR = {"x-user": "admin@x.test"}, {"x-user": "hr@x.test"}
TEST_LABELS = ("аудит безпеки ще не пройдено", ">тестовий режим</span>", "естові цикли", "естових циклів", "естового циклу")


class Repo:
    def get_scopes(self, conn, email):
        return {"admin@x.test": {"surveys_admin"}, "hr@x.test": {"surveys_hr"}}.get(email, {"surveys_key_holder"})


def make_app(web, mode, test_keys=False):
    def me(request: Request):
        if not request.headers.get("x-user"):
            raise HTTPException(status_code=401)
        return request.headers["x-user"]

    app, get_conn = FastAPI(), lambda: web
    app.state.manual_scores = True  # as with SURVEYS_MANUAL_SCORES=1
    test, dev = mode == "test", mode == "dev"
    app.add_middleware(SessionMiddleware, secret_key="s" * 32)
    cycle_setup.register(app, Repo(), repo_cycles, get_conn, me, test, dev_launch=dev)
    unlock.register(app, Repo(), get_conn, me, test, dev_launch=dev, test_keys=test_keys, master_key=MASTER)
    report_check.register(app, Repo(), get_conn, me, test, dev_launch=dev)
    results.register(app, Repo(), get_conn, me, test, dev_launch=dev)
    receipt.register(app, get_conn, me, test, dev_launch=dev)
    return TestClient(app, follow_redirects=False)


def aggregated(admin, cid, reviewee):
    """What the aggregate job leaves behind, written by hand (the job itself: test_surveys_aggregate_job.py)."""
    admin.execute("INSERT INTO published_counts (cycle_id, received, destroyed) VALUES (%s, 1, 1) ON CONFLICT (cycle_id) "
                  "DO UPDATE SET received = 1, destroyed = 1", (cid,))
    admin.execute("INSERT INTO report (cycle_id, reviewee, payload) VALUES (%s, %s, %s)",
                  (cid, reviewee, sealed(admin, cid, reviewee,
                                         {"questions": [], "total": {"groups": {}, "average": {"shown": True, "mean": 4.0}}})))


def later_steps(cid, holder):
    """Every request after launch: (who, method, path, form data or JSON body)."""
    share = {"window_id": str(uuid.uuid4()), "ciphertext_b64": base64.b64encode(b"\x01" * 60).decode()}
    form = {"cycle": str(cid), "reviewee": holder, "manager": "m@x.test", "all": "1"}
    return [(ADM, "post", f"/app/admin/cycles/{cid}/close", {}), (ADM, "post", f"/app/unlock/{cid}/open", {}),
            (ADM, "post", f"/app/unlock/{cid}/cancel", {}), ({"x-user": holder}, "get", f"/app/unlock/{cid}/window", None),
            ({"x-user": holder}, "post", f"/app/unlock/{cid}/share", share),
            *[(HR, "post", f"/app/results/{p}", form) for p in ("calibrate", "access", "release")],
            ({"x-user": holder}, "get", f"/app/cycles/{cid}/receipts", None)]


@db
@pytest.mark.parametrize("mode,real_run,text", [
    ("real", False, cycle_kind.NOT_A_REAL_CYCLE), ("test", True, cycle_kind.REAL_CYCLE_HERE), ("dev", True, cycle_kind.REAL_CYCLE_HERE)])
def test_a_process_refuses_every_step_of_the_other_kind_and_writes_nothing(conns, mode, real_run, text):
    admin, web, _ = conns
    x = Launch(admin)
    if real_run:
        cid = x.run(web)
    else:  # launched, TEST-named, never marked real
        cid = draft(admin)
        admin.execute("INSERT INTO participant (cycle_id, reviewee, reviewer, role, approved) VALUES (%s, %s, %s, 'self', true)",
                      (cid, x.emails[0], x.emails[0]))
        admin.execute("UPDATE cycle SET status = 'launched' WHERE id = %s", (cid,))
    client = make_app(web, mode)

    def state():
        return admin.execute("SELECT status, (SELECT count(*) FROM cycle_audit WHERE cycle_id = c.id) FROM cycle c WHERE id = %s",
                             (cid,)).fetchone()
    before = state()
    for who, method, path, body in later_steps(cid, x.emails[0]):
        kw = {} if body is None else {"json": body} if path.endswith("/share") else {"data": body}
        r = getattr(client, method)(path, headers=who, **kw)
        assert r.status_code == 409 and text in r.text, path
    assert state() == before
    close_raw(admin, cid)
    assert cid not in [c["id"] for c in repo_unlock.closed_cycles(web, mode)]
    assert cid not in [c["id"] for c in repo_unlock.my_holder_cycles(web, x.emails[0], mode)]


@db
def test_a_real_cycle_goes_from_close_to_receipts_in_a_real_process(conns):
    admin, web, agg = conns
    x = Launch(admin)
    cid = x.run(web)
    an_admin.make(admin, "admin@x.test")
    client = make_app(web, "real")
    pages = [client.get(f"/app/admin/cycles/{cid}", headers=ADM).text]
    assert client.post(f"/app/admin/cycles/{cid}/close", headers=ADM).status_code == 303
    admin.execute("INSERT INTO cycle_flushed (cycle_id) VALUES (%s)", (cid,))
    aggregate_destroy.reshuffle(agg, str(cid))
    assert client.post(f"/app/unlock/{cid}/open", headers=ADM).status_code == 303
    wid = str(admin.execute("SELECT id FROM unlock_window WHERE cycle_id = %s", (cid,)).fetchone()[0])
    unlock_worker.start(agg, wid, "img")
    holder = {"x-user": x.emails[0]}
    pages += [client.get("/app/unlock", headers=ADM).text, client.get("/app/unlock", headers=holder).text]
    assert "Q3 360" in pages[1] and "Відбиток вікна" in pages[2]
    assert client.get(f"/app/unlock/{cid}/window", headers=holder).json()["window_id"] == wid
    share = {"window_id": wid, "ciphertext_b64": base64.b64encode(b"\x01" * 60).decode()}
    assert client.post(f"/app/unlock/{cid}/share", json=share, headers=holder).json() == {"ok": True}
    assert client.post(f"/app/unlock/{cid}/cancel", headers=ADM).status_code == 303
    assert admin.execute("SELECT status FROM unlock_window WHERE id = %s", (wid,)).fetchone()[0] == "cancelled"

    who = x.emails[0]
    aggregated(admin, cid, who)
    admin.execute("INSERT INTO directory (work_email, display_name, person_key) VALUES ('hr@x.test', 'HR', 'k-hr') "
                  "ON CONFLICT DO NOTHING")
    page = client.get(f"/app/results?tab=cal&cycle={cid}", headers=HR).text
    assert "Редагування вимкнено" not in page and "<select disabled" not in page
    form = {"cycle": str(cid), "reviewee": who, "manager": x.emails[1], "all": "1", "confirm": "1", f"c:{who}": "4.5", f"w:{who}": "причина"}
    for path, expected in (("calibrate", 403), ("access", 409), ("check", 303), ("release", 303)):  # no score by hand; 0104: no other manager
        assert client.post(f"/app/results/{path}", data=form, headers=HR).status_code == expected, path
    assert admin.execute("SELECT status FROM cycle WHERE id = %s", (cid,)).fetchone()[0] == "released"
    admin.execute("INSERT INTO receipt (cycle_id, receipt_hash) VALUES (%s, %s)", (cid, b"\x02" * 32))
    got = client.get(f"/app/cycles/{cid}/receipts", headers=holder).json()
    assert got["counted"] is True and "02" * 32 in json.dumps(got)  # a stored row, read over the app's dict-row connection
    for text in pages:
        assert not [t for t in TEST_LABELS if t in text]


@db
def test_test_keys_never_unlock_a_real_cycle_and_the_label_stays_in_test_mode(conns, monkeypatch):
    admin, web, _ = conns
    cid = Launch(admin).run(web)
    close_raw(admin, cid)
    monkeypatch.setattr("veilback.web.testkeys.unlock", lambda *a, **k: pytest.fail("unlocked"))
    for mode in ("real", "test"):
        client = make_app(web, mode, test_keys=True)
        assert client.post(f"/app/unlock/{cid}/test-keys", headers=ADM).status_code == 409
    assert ">тестовий режим</span>" in client.get("/app/unlock", headers=ADM).text


def test_lists_follow_the_step_rule_and_real_mode_never_lists_a_pulse_wave():
    rows = [{"id": i, "name": n, "kind": k, "real_run": r} for i, (n, k, r) in enumerate(
        [("Q3", "360", True), ("TEST x", "360", False), ("Q3 old", "360", False), ("TEST p", "pulse", False), ("P", "pulse", True)])]
    ids = {m: [r["id"] for r in repo_unlock._admitted(rows, m)] for m in ("real", "test", "dev")}
    assert ids == {"real": [0], "test": [1, 3], "dev": [1, 2, 3]}


@pytest.mark.parametrize("mode,name,status", [("real", "TEST w", 403), ("real", "Q3", 403), ("test", "Q3", 403), ("test", "TEST w", 200),
                                              ("dev", "Q3", 200)])
def test_a_pulse_wave_this_process_may_not_run_gets_no_ballot(mode, name, status):
    issued = []
    fake = types.SimpleNamespace(get_wave=lambda conn, cid: {"name": name}, issue_ballot=lambda *a: issued.append(a) or "sig")
    app = FastAPI()
    pulse.register(app, None, lambda: None, lambda: "ann@x.test", mode == "test", pulse=fake, master_key="k", dev_launch=mode == "dev")
    r = TestClient(app).post(f"/app/pulse/answer/{uuid.uuid4()}/ballot", json={"blinded": "AA=="})
    assert r.status_code == status and len(issued) == (status == 200)


# --- the jobs: real answers are never destroyed on the directory's word alone
def closed_real(admin, web, gone=0):
    """A closed real cycle with one stored answer; `gone` of its holders are missing from the directory."""
    x = Launch(admin)
    cid = x.run(web)
    admin.execute("INSERT INTO published_counts (cycle_id) VALUES (%s)", (cid,))
    admin.execute("INSERT INTO submission (id, cycle_id, target_commit, ciphertext) VALUES (gen_random_uuid(), %s, %s, %s)", (cid, b"t" * 32, b"c" * 60))
    close_raw(admin, cid)
    admin.execute("DELETE FROM directory WHERE person_key = ANY(%s)", (x.keys[:gone],))
    return x, str(cid)


def left(admin, cid):
    return admin.execute("SELECT status, (SELECT count(*) FROM submission s WHERE s.cycle_id = c.id) FROM cycle c WHERE id = %s",
                         (cid,)).fetchone()


@db
def test_a_real_cycle_whose_holders_appear_gone_waits_for_a_named_operator(conns, dbname, monkeypatch, capsys):  # noqa: F811
    admin, web, agg = conns
    x, cid = closed_real(admin, web, gone=2)
    monkeypatch.setenv("SURVEYS_EXPECTED_DB", dbname)
    monkeypatch.setenv(aggregate_destroy.ENV_DSN, psycopg.conninfo.make_conninfo(ADMIN_URL, dbname=dbname, options="-c role=surveys_aggregate"))
    assert unlock_worker.main(["--window", str(uuid.uuid4())]) == 1  # the real worker start; no such window
    out = capsys.readouterr().out
    assert f"--abandon {cid} --operator" in out and f"{cid} can never be opened" not in out
    assert left(admin, cid) == ("closed", 1)

    # the holders come back (the directory copy was wrong): the confirmation is refused, nothing changes
    for e, k in zip(x.emails[:2], x.keys[:2]):
        admin.execute("INSERT INTO directory (work_email, display_name, person_key) VALUES (%s, %s, %s)", (e, e, k))
    command = ["--abandon", cid, "--operator", "Ops@x.test"]
    assert lifecycle.main(command) == 1 and "nothing changed" in capsys.readouterr().err
    assert cid not in lifecycle.awaiting_operator(agg) and left(admin, cid) == ("closed", 1)

    admin.execute("DELETE FROM directory WHERE person_key = ANY(%s)", (x.keys[:2],))
    for bad in (["--abandon", cid], ["--operator", "ops@x.test"], ["--abandon", "all", "--operator", "ops@x.test"]):
        with pytest.raises(SystemExit):  # the command must name the operator and one cycle
            lifecycle.main(bad)
    assert lifecycle.main(["--abandon", cid, "--operator", "nobody"]) == 1 and left(admin, cid) == ("closed", 1)
    assert lifecycle.main(command) == 0 and left(admin, cid) == ("abandoned", 0)
    assert admin.execute("SELECT actor FROM cycle_audit WHERE cycle_id = %s AND action = 'abandon'", (cid,)).fetchall() == [("ops@x.test",)]
    assert admin.execute("SELECT abandon_reason, destroyed FROM published_counts WHERE cycle_id = %s", (cid,)).fetchone() == ("holders_left", 1)


@db
def test_two_leak_reports_still_abandon_a_real_cycle_and_a_test_cycle_keeps_the_automatic_rule(conns):
    admin, web, agg = conns
    _, leaked = closed_real(admin, web, gone=2)
    admin.execute("INSERT INTO holder_leak (cycle_id, email, fingerprint) SELECT cycle_id, email, fingerprint FROM cycle_holder "
                  "WHERE cycle_id = %s AND idx IN (1, 2)", (leaked,))
    test = str(draft(admin))
    for i in (1, 2, 3):  # nobody of them is in the directory
        admin.execute("INSERT INTO cycle_holder (cycle_id, idx, email, public_key, fingerprint) VALUES (%s, %s, %s, %s, %s)",
                      (test, i, f"g{i}@x.test", bytes([i]) * 32, hashlib.sha256(bytes([i]) * 32).hexdigest()))
    admin.execute("INSERT INTO published_counts (cycle_id) VALUES (%s)", (test,))
    close_raw(admin, test)
    _, one_gone = closed_real(admin, web, gone=1)
    done = lifecycle.abandon_unopenable(agg)
    assert {leaked, test} <= set(done) and one_gone not in done
    assert left(admin, leaked) == ("abandoned", 0) and left(admin, one_gone) == ("closed", 1)
    actors = {str(c): a for c, a in admin.execute("SELECT cycle_id, actor FROM cycle_audit WHERE action = 'abandon'").fetchall()}
    assert actors[leaked] == actors[test] == lifecycle.SYSTEM_ACTOR
    with pytest.raises(lifecycle.LifecycleError, match="nothing changed"):  # the command is no way around the rules
        lifecycle.abandon_confirmed(agg, one_gone, operator="ops@x.test")


@db
def test_a_job_started_in_test_mode_still_treats_a_real_cycle_as_real_data(conns):
    admin, web, agg = conns
    _, cid = closed_real(admin, web)
    env = {"SURVEYS_RUN_MODE": "test"}
    assert aggregate_destroy.real_data_for(agg, cid, env) is True
    assert unlock_worker.paraphraser_from_env(env, True).drop_on_fallback is True
    assert aggregate_destroy.real_data_for(agg, str(draft(admin)), env) is False
