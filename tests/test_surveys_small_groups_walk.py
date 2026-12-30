"""The switch `small_groups` on the real path: launch, letter, form, relay, unlock, stored report, trust page."""
import json
import random
from datetime import datetime, timezone
from types import SimpleNamespace

import psycopg
from fastapi.testclient import TestClient
from psycopg.rows import dict_row

from older_cycle import decided
from test_surveys_testkeys import ADMIN_URL, conns, db, dbname  # noqa: F401  (fixtures)
from test_surveys_testkeys_walk import ADMIN, ANN, MASTER, PEERS, as_, make_app, relay_for, seed_cycle
from veilback.jobs import aggregate_destroy, notify_sender, unlock_worker
from veilback.web import dev_fake_fill, report_seal
from veilback.web.screens import answer_form


@db
def test_a_cycle_launched_with_the_switch_from_the_form_to_the_stored_report(conns, dbname, monkeypatch):  # noqa: F811
    admin, web, agg = conns
    admin.execute("UPDATE rule_switch SET is_on = true WHERE code = 'small_groups'")
    client, peer = make_app(web, enabled=True), PEERS[0]
    cid = seed_cycle(admin, "TEST small")
    admin.execute("DELETE FROM participant WHERE cycle_id = %s AND reviewer = ANY(%s)", (cid, PEERS[1:]))
    decided(admin, cid)
    assert client.post(f"/app/admin/cycles/{cid}/launch", data={"test_keys": "1"}, headers=as_(ADMIN)).status_code == 303
    admin.execute("UPDATE rule_switch SET is_on = false WHERE code = 'small_groups'")  # a launched cycle keeps its rule
    with psycopg.connect(psycopg.conninfo.make_conninfo(ADMIN_URL, dbname=dbname), autocommit=True,
                         row_factory=dict_row) as sender:
        sender.execute("SET ROLE surveys_notify")
        notify_sender.queue_events(sender, datetime.now(timezone.utc))
        sent = []
        cfg = {"webhook_url": "https://x.test", "mode": "live", "allowlist": [], "link": "https://s/app/",
               "secret": "s", "dev_env": False, "share_links": False}
        monkeypatch.setattr(notify_sender.wiring, "notifier",
                            lambda: SimpleNamespace(send=None, blocked_errors=(), send_errors=()))
        notify_sender.send_pending(sender, datetime.now(timezone.utc), cfg,
                                   send=lambda u, p, **kw: sent.append(p) or SimpleNamespace(status="sent"))
    letters = {p["recipient_email"]: json.dumps(p, ensure_ascii=False) for p in sent}
    assert "єдина людина, яка оцінює" in letters[peer] and "єдина людина" not in letters[ANN]

    rng = random.Random(7)
    app, batcher, pool = relay_for(dbname, monkeypatch)
    with TestClient(app) as rc:
        ctx = dev_fake_fill.load_context(web, cid)
        for reviewer, role in [(ANN, "self"), (peer, "peer")]:
            handle = answer_form.form_href(cid, role, ANN).rsplit("/", 1)[1]
            page = client.get(f"/app/reviews/a/{handle}", headers=as_(reviewer)).text
            assert ("af-small-group" in page) == (role == "peer")
            if role == "peer":
                assert "єдина людина, яка оцінює" in page and "лише разом з іншими" not in page
            assert dev_fake_fill.fill_one(web, ctx, MASTER, cid, {"reviewer": reviewer, "reviewee": ANN, "role": role},
                                          0.0, rng, post=lambda body: rc.post("/b/submit", content=body).json()
                                          ["status"]) == "stored"
        assert client.post(f"/app/admin/cycles/{cid}/close", headers=as_(ADMIN)).status_code == 303
        batcher.flush_cycle(str(cid))
    pool.close()
    aggregate_destroy.reshuffle(agg, str(cid))
    assert client.post(f"/app/unlock/{cid}/open", headers=as_(ADMIN)).status_code == 303
    wid = str(admin.execute("SELECT id FROM unlock_window WHERE cycle_id = %s", (cid,)).fetchone()[0])
    priv, _ = unlock_worker.start(agg, wid, "test-image")
    assert client.post(f"/app/unlock/{cid}/test-keys", headers=as_(ADMIN)).status_code == 303
    assert unlock_worker.poll_once(agg, wid, priv) == "done"
    sealed = web.execute("SELECT payload FROM report WHERE cycle_id = %s AND reviewee = %s", (cid, ANN)).fetchone()
    made = report_seal.for_cycle(web, cid).open(ANN, "payload", sealed["payload"])
    group = made["questions"][0]["groups"]["peer"]
    assert made["small_groups"] is True and group["shown"] and "n" not in group
    trust = client.get("/app/trust", headers=as_(peer)).text
    assert "trust-small-groups" in trust and "TEST small" in trust
    assert "trust-small-groups" not in client.get("/app/trust", headers=as_(PEERS[2])).text
