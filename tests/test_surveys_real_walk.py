"""A REAL 360 cycle from holder keys to the published report: the real app in real mode with real cycles on, the real queries
and account binding, the real relay, mail queue and unlock worker, and the browser's own JS under node for everything a holder's
browser does (key file, proof of possession, cycle code, unlock share). Respondents repeat the form's steps in Python (blind
issuance on the app, encrypted answer on the relay). Only the sign-in provider, the mail transport and the signing key size
are stubbed. Needs VEILBACK_TEST_PG_ADMIN_URL and node."""
import base64
import hashlib
import json
import random
import shutil
from datetime import datetime, timezone

import pytest
from fastapi.testclient import TestClient

from older_cycle import decided
from veilback.core import blind_ballot, cycle_kind, protocol, shamir, wiring
from veilback.core.answer_schema import SALT_BYTES, SCHEMA_VERSION, pad_plaintext
from veilback.core.hpke import encrypt_answer
from veilback.jobs import aggregate_destroy, notify_sender, unlock_worker
from veilback.web import dev_fake_fill, holders, testkeys
from veilback.web.screens import answer_form, launch as launch_screen
from test_surveys_holder_code import app_for, csrf, node, notify_conn, run_node, signed_in  # noqa: F401
from test_surveys_real_run import person
from test_surveys_real_steps import TEST_LABELS
from test_surveys_testkeys import MASTER, conns, db, dbname  # noqa: F401  (fixtures)
from test_surveys_testkeys_walk import relay_for
from test_surveys_web_shell import SETTINGS, FakeMsal
from veilback.web.web import create_app
from sealed import opened

ADMIN, HR, ANN, BOSS = "admin@x.test", "hr@x.test", "ann@x.test", "boss@x.test"
PEERS = ["p1@x.test", "p2@x.test", "p3@x.test"]
REPORTS = ["r1@x.test", "r2@x.test"]  # below the threshold of 3: their group must stay hidden
HOLDERS = ["h1@x.test", "h2@x.test", "h3@x.test"]
ASSIGNED = [(ANN, "self"), (BOSS, "manager"), *[(p, "peer") for p in PEERS], *[(r, "report") for r in REPORTS]]
NOT_IN_REAL = (*TEST_LABELS, "тест ·", "лише тестові", "відповіді тестові", "ТЕСТОВИЙ РЕЖИМ", testkeys.NO_ANONYMITY)


def seed_people(admin):
    scopes = {ADMIN: ("surveys_admin",), HR: ("surveys_hr",), **{h: ("surveys_key_holder",) for h in HOLDERS}}
    for email in [ADMIN, HR, *HOLDERS, *(e for e, _ in ASSIGNED)]:
        person(admin, email, "pk-" + email, scopes.get(email, ()))
        admin.execute("INSERT INTO person_source (source_id, person_key) VALUES (%s, %s)", ("src-" + email, "pk-" + email))
    for kind in ("directory", "grants"):  # real mode refuses privileged pages on stale copies
        admin.execute("INSERT INTO sync_status (sync_type, last_success_at) VALUES (%s, now())", (kind,))


def draft_cycle(admin, name):
    cid = admin.execute("INSERT INTO cycle (name, closes_at, forms_together) VALUES (%s, now() + interval '30 days', false) RETURNING id", (name,)).fetchone()[0]
    admin.execute("INSERT INTO cycle_question (cycle_id, position, question_id) VALUES (%s, 1, 'q1')", (cid,))
    for reviewer, role in ASSIGNED:
        admin.execute("INSERT INTO participant (cycle_id, reviewee, reviewer, role, approved) VALUES (%s, %s, %s, %s, true)",
                      (cid, ANN, reviewer, role))
    return cid


def token(client):
    return {"x-csrf-token": csrf(client)}


def make_holder(client, email, passphrase, tmp_path):
    """The holder's own key file, made, registered and confirmed with the page's own JS."""
    key_file = json.loads(run_node(tmp_path, r"""
const hk = await import(at("js/holder_key.js"));
const { publicRaw, privateRaw } = await hk.generateHolderKey();
console.log(JSON.stringify(await hk.sealKeyFile(input.email, publicRaw, privateRaw, input.pass)));
""", email=email, **{"pass": passphrase}))
    body = {"public_key_b64": key_file["public_key_b64"], "fingerprint": key_file["fingerprint"]}
    assert client.post("/app/holder/key", json=body, headers=token(client)).status_code == 200
    ch = client.post("/app/holder/key/challenge", json={"fingerprint": key_file["fingerprint"]}, headers=token(client)).json()
    answer = run_node(tmp_path, r"""
const hk = await import(at("js/holder_key.js"));
const o = await hk.openKeyFile(input.file, input.pass);
console.log(hk.b64(await hk.openPopChallenge(o.privateRaw, input.sealed, input.ns, input.email, o.fingerprint)));
""", file=key_file, sealed=ch["sealed_b64"], ns=protocol.namespace(), email=email, **{"pass": passphrase})
    r = client.post("/app/holder/key/verify", headers=token(client),
                    json={"fingerprint": key_file["fingerprint"], "token_b64": ch["token_b64"], "response_b64": answer})
    assert r.json() == {"ok": True}
    return key_file


def respond(app, relay_client, cid, reviewer, role, announced, rng):
    """One respondent: the served keys must hash to the announced code, then blind issuance, the encrypted answer through the
    relay and the done flag. Returns (the finalized ballot message, the form page)."""
    c = signed_in(app, reviewer)
    form = c.get(answer_form.form_href(cid, role, ANN))
    assert form.status_code == 200
    keys = c.get(f"/app/cycles/{cid}/keys").json()["keys"]
    hpke_pub = base64.b64decode(c.get(f"/app/reviews/{cid}/hpke-key").json()["public_key"])
    der = {k["role"]: base64.b64decode(k["public_key"]) for k in keys}
    assert blind_ballot.keyset_code(der, hpke_pub) == announced
    from cryptography.hazmat.primitives import serialization
    pk = serialization.load_der_public_key(der[role])
    ballot = blind_ballot.blind(pk, blind_ballot.prepare(blind_ballot.ballot_message(str(cid), ANN, role)),
                                blind_ballot.ballot_info(str(cid), ANN, role))
    signed = c.post(f"/app/cycles/{cid}/ballots", headers=token(c),
                    content=json.dumps({"reviewee": ANN, "role": role, "blinded": base64.b64encode(ballot.blinded_msg).decode()}))
    assert signed.status_code == 200, signed.text
    sig = blind_ballot.finalize(pk, ballot, base64.b64decode(signed.text))
    salt = base64.b64encode(rng.randbytes(SALT_BYTES)).decode()
    plain = json.dumps({"v": SCHEMA_VERSION, "reviewee": ANN, "role": role, "salt": salt, "attempt": 0,
                        "answers": dev_fake_fill.make_answers(rng, [{"question_id": "q1", "has_comment": False}], 0.0)}).encode()
    body = {"cycle_id": str(cid), "reviewee": ANN, "role": role, "salt": salt,
            "message": base64.b64encode(ballot.message).decode(), "signature": base64.b64encode(sig).decode(),
            "ciphertext": base64.b64encode(encrypt_answer(hpke_pub, str(cid), pad_plaintext(plain))).decode()}
    assert relay_client.post("/b/submit", content=json.dumps(body)).json()["status"] == "stored"
    assert c.post(f"/app/cycles/{cid}/done", data={"csrf": csrf(c), "reviewee": ANN, "role": role}).status_code == 303
    return ballot.message, form.text


@db
@node
def test_a_real_cycle_from_holder_keys_to_the_report(conns, dbname, monkeypatch, tmp_path):  # noqa: F811
    admin, web, agg = conns
    monkeypatch.setattr(launch_screen, "signer_key_bits", lambda mode, env=None: 1024)  # 2048-bit safe primes take minutes
    port = type("Port", (), {"modes": ("off", "allowlist", "live"), "blocked_errors": (), "send_errors": (),
                             "dev_env": staticmethod(lambda: False), "send": None})()
    monkeypatch.setattr(wiring, "notifier", lambda: port)
    seed_people(admin)
    import contextlib
    import dataclasses
    app = create_app(dataclasses.replace(SETTINGS, real_cycles=True, manual_scores=True, announce_place="канал «Усі»"),
                     connect=lambda: contextlib.nullcontext(web), msal_app=(msal := FakeMsal()), master_key=MASTER)
    app.state.fake_msal = msal
    pages = {}

    # three holders, each with an own key file; the admin is not one of them
    who = {h: signed_in(app, h) for h in HOLDERS}
    files = {h: make_holder(who[h], h, f"correct horse battery {i}", tmp_path) for i, h in enumerate(HOLDERS)}
    assert len({f["fingerprint"] for f in files.values()}) == 3
    pages["holder_key"] = who[HOLDERS[0]].get("/app/holder/key").text

    boss_admin = signed_in(app, ADMIN)
    cid = draft_cycle(admin, "Q3 360")
    pages["setup_draft"] = boss_admin.get(f"/app/admin/cycles/{cid}").text
    pages["launch_draft"] = boss_admin.get(f"/app/admin/cycles/{cid}/launch").text
    assert f'value="{ADMIN}"' not in pages["launch_draft"] and all(f'value="{h}"' in pages["launch_draft"] for h in HOLDERS)
    decided(admin, cid)
    r = boss_admin.post(f"/app/admin/cycles/{cid}/launch",
                        data={"csrf": csrf(boss_admin), **{f"holder{i}": h for i, h in enumerate(HOLDERS, 1)}})
    assert r.status_code == 303, r.text
    assert admin.execute("SELECT status, real_run, test_keys FROM cycle WHERE id = %s", (cid,)).fetchone() == ("launched", True, False)
    pages["launched"] = boss_admin.get(f"/app/admin/cycles/{cid}/launch").text
    pages["setup_launched"] = boss_admin.get(f"/app/admin/cycles/{cid}").text

    # the code: each holder's browser computes the same one; the launch mail is queued only after the announcement
    cfg = {"mode": "live", "webhook_url": "u", "secret": None, "link": "https://surveys.test/app/", "allowlist": frozenset(),
           "dev_env": False, "announce_place": "канал «Усі»"}
    sent = []

    def send(url, payload, **kw):
        sent.append(payload)
        return type("Sent", (), {"status": "sent"})()

    def queued():
        return admin.execute("SELECT count(*) FROM notify_outbox WHERE cycle_id = %s", (cid,)).fetchone()[0]

    with notify_conn(dbname) as nc:
        notify_sender.run_pass(nc, datetime.now(timezone.utc), cfg, send)
        assert queued() == 0 and not sent
        codes = {run_node(tmp_path, "console.log(await hc.codeOf(input.answer));",
                          answer=who[h].get(f"/app/holder/code/{cid}/keys").json()) for h in HOLDERS}
        assert len(codes) == 1
        announced = codes.pop()
        pages["holder_code"] = who[HOLDERS[0]].get("/app/holder/code").text
        r = who[HOLDERS[0]].post(f"/app/holder/code/{cid}/announced", data={"csrf": csrf(who[HOLDERS[0]])})
        assert r.status_code == 303
        notify_sender.run_pass(nc, datetime.now(timezone.utc), cfg, send)
    assert {p["recipient_email"] for p in sent} == {e for e, _ in ASSIGNED} and announced not in str(sent)

    # everybody answers
    rng = random.Random(7)
    relay_app, batcher, pool = relay_for(dbname, monkeypatch)
    with TestClient(relay_app) as rc:
        messages = {}
        for reviewer, role in ASSIGNED:
            messages[reviewer], pages["form_" + reviewer] = respond(app, rc, cid, reviewer, role, announced, rng)
            assert announced not in pages["form_" + reviewer]

        # the same process runs no TEST cycle: nothing but a cycle launched as real
        other = draft_cycle(admin, "TEST old")
        assert boss_admin.post(f"/app/admin/cycles/{other}/launch",
                               data={"csrf": csrf(boss_admin), "test_keys": "1"}).status_code == 409
        admin.execute("UPDATE cycle SET status = 'launched' WHERE id = %s", (other,))
        r = boss_admin.post(f"/app/admin/cycles/{other}/close", data={"csrf": csrf(boss_admin)})
        assert r.status_code == 409 and cycle_kind.NOT_A_REAL_CYCLE in r.text
        ann = signed_in(app, ANN)
        r = ann.post(f"/app/cycles/{other}/ballots", headers=token(ann),
                     content=json.dumps({"reviewee": ANN, "role": "self", "blinded": "AA=="}))
        assert r.status_code == 403

        assert boss_admin.post(f"/app/admin/cycles/{cid}/close", data={"csrf": csrf(boss_admin)}).status_code == 303
        batcher.flush_cycle(str(cid))  # what the relay tick does for a closed cycle (G3, G7)
    pool.close()
    assert admin.execute("SELECT count(*) FROM submission WHERE cycle_id = %s", (cid,)).fetchone()[0] == len(ASSIGNED)

    # unlock: one share is not enough, the second of three is
    assert aggregate_destroy.reshuffle(agg, str(cid)) == len(ASSIGNED)
    assert boss_admin.post(f"/app/unlock/{cid}/open", data={"csrf": csrf(boss_admin)}).status_code == 303
    wid = str(admin.execute("SELECT id FROM unlock_window WHERE cycle_id = %s", (cid,)).fetchone()[0])
    priv, fp = unlock_worker.start(agg, wid, "test-image")
    pages["unlock_admin"] = boss_admin.get("/app/unlock").text

    def confirm(holder):
        c, i = who[holder], HOLDERS.index(holder)
        pages["unlock_" + holder] = c.get("/app/unlock").text
        win = c.get(f"/app/unlock/{cid}/window").json()
        out = json.loads(run_node(tmp_path, r"""
const u = await import(at("js/unlock.js"));
console.log(JSON.stringify(await u.prepareConfirmation({ file: input.file, passphrase: input.pass, typedCode: input.code, win: input.win, ns: input.ns })));
""", file=files[holder], code=shamir.display_fingerprint(fp), win=win, ns=protocol.namespace(), **{"pass": f"correct horse battery {i}"}))
        r = c.post(f"/app/unlock/{cid}/share", headers=token(c),
                   json={"window_id": wid, "ciphertext_b64": out["ciphertextB64"]})
        assert r.json() == {"ok": True}, r.text

    confirm(HOLDERS[0])
    assert unlock_worker.poll_once(agg, wid, priv) == "waiting"
    assert admin.execute("SELECT count(*) FROM report WHERE cycle_id = %s", (cid,)).fetchone()[0] == 0
    confirm(HOLDERS[2])
    assert unlock_worker.poll_once(agg, wid, priv) == "done"

    counts = admin.execute("SELECT received, rejected, destroyed FROM published_counts WHERE cycle_id = %s", (cid,)).fetchone()
    assert counts == (len(ASSIGNED), 0, len(ASSIGNED))
    for table in ("submission", "wrapped_share", "spent_token"):
        assert admin.execute(f"SELECT count(*) FROM {table} WHERE cycle_id = %s", (cid,)).fetchone()[0] == 0, table
    assert admin.execute("SELECT count(*) FROM unlock_share WHERE window_id = %s", (wid,)).fetchone()[0] == 0
    assert admin.execute("SELECT count(*), count(sign_private_key_enc) FROM cycle_role_key WHERE cycle_id = %s",
                         (cid,)).fetchone() == (4, 0)
    groups = opened(admin, cid, ANN, admin.execute(
        "SELECT payload FROM report WHERE cycle_id = %s AND reviewee = %s", (cid, ANN)).fetchone()[0])["total"]["groups"]
    assert groups["peer"]["shown"] is True and groups["report"]["shown"] is False  # the threshold of 3

    # calibrate, name the manager with access, release; the reviewee reads it
    boss_hr = signed_in(app, HR)
    pages["results_cal"] = boss_hr.get(f"/app/results?tab=cal&cycle={cid}").text
    form = {"csrf": csrf(boss_hr), "cycle": str(cid), "reviewee": ANN, "manager": BOSS, "all": "1", "confirm": "1", f"c:{ANN}": "4.5",
            f"w:{ANN}": "причина"}
    assert boss_hr.post(f"/app/reports/{cid}/{ANN}/check", data={"csrf": form["csrf"], "action": "mark"}).status_code == 303
    for path, expected in (("calibrate", 403), ("access", 409), ("release", 303)):  # no score by hand; 0104: no other manager
        assert boss_hr.post(f"/app/results/{path}", data=form).status_code == expected, path
    assert admin.execute("SELECT status FROM cycle WHERE id = %s", (cid,)).fetchone()[0] == "released"
    pages["results_rel"] = boss_hr.get(f"/app/results?tab=rel&cycle={cid}").text
    ann = signed_in(app, ANN)
    report = ann.get(f"/app/reports/{cid}/{ANN}")
    assert report.status_code == 200 and "причина" not in report.text
    pages["report"] = report.text

    # each respondent's browser receipt (the form's own function) is on the published list
    listed = signed_in(app, PEERS[0]).get(f"/app/cycles/{cid}/receipts").json()
    mine = run_node(tmp_path, "console.log(await af.receiptHash(af.unb64(input.m), input.ns));",
                    m=base64.b64encode(messages[PEERS[0]]).decode(), ns=protocol.namespace())
    assert listed["counted"] is True and "no_anonymity" not in listed
    assert mine in listed["receipts"] and len(set(listed["receipts"])) == len(ASSIGNED)

    pages["home"] = signed_in(app, PEERS[0]).get("/app/").text
    for name, text in pages.items():
        assert not [t for t in NOT_IN_REAL if t in text], name
