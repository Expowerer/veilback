"""K14/U3-L: the unlock worker (runs as surveys_aggregate) calls lifecycle.abandon_unopenable when it starts."""
import contextlib

from veilback.jobs import lifecycle, unlock_worker


def test_surveys_K14_unlock_worker_abandons_unopenable_cycles_at_start(monkeypatch, capsys):
    calls = []
    monkeypatch.setenv("SURVEYS_TEST_MODE", "1")  # the fake connection cannot answer current_database()
    monkeypatch.setenv(unlock_worker.job.ENV_DSN, "postgresql://unused")
    monkeypatch.setattr(unlock_worker.psycopg, "connect", lambda *a, **k: contextlib.nullcontext(object()))
    monkeypatch.setattr(unlock_worker.protocol, "check_db", lambda conn: None)  # the fake connection has no protocol_config
    monkeypatch.setattr(lifecycle, "carry_out_cancellations", lambda conn: [])  # 0350: before the abandon step
    monkeypatch.setattr(lifecycle, "abandon_unopenable", lambda conn: calls.append(conn) or {"cyc-1": {"destroyed": 3}})
    monkeypatch.setattr(lifecycle, "awaiting_operator", lambda conn: ["cyc-2"])  # a real cycle: reported, not destroyed
    monkeypatch.setattr(unlock_worker, "start", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("stop here")))
    assert unlock_worker.main(["--window", "w"]) == 1  # stopped by the stub right after the abandon step
    out = capsys.readouterr().out
    assert len(calls) == 1 and "cyc-1" in out
    assert "--abandon cyc-2 --operator" in out and "nothing was destroyed" in out
