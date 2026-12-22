"""TEST-ONLY holder keys (migration 0057). A cycle launched with `test_keys` has three SYSTEM holders: their X25519 key pairs
are derived on demand from the master key, the cycle id and the seat index. Nothing is stored (no private key, no holder_key
row, no file), nothing is logged and no key ever goes to a browser. Because the server can open every share of such a cycle,
the cycle gives NO anonymity guarantee and is for testing only.

Admission, all of it enforced here in Python and re-checked at both entry points (launch, unlock action):
  1. the deployment setting SURVEYS_TEST_KEYS (default off);
  2. test or dev run mode (real mode refuses: `holders.require_test_cycle`, core/run_mode.py semantics);
  3. a TEST cycle (`holders.require_test_cycle`: name TEST* in test mode, any name on the dev host).
The database adds only what Python cannot: the flag is fixed after draft, and the two directory-tied guards skip their
holder check for a flagged cycle. A cycle without the flag takes none of the paths in this module."""
import hashlib
import hmac

from veilback.i18n import tr
from veilback.core import hpke, wiring
from veilback.web import holders, repo_unlock

SEATS = 3
SEAT_DOMAIN = "test-keys.invalid"  # RFC 2606 .invalid: never a real mailbox, so never a directory person

UNLOCK_NOTE = "test keys unlock: the system confirmed every seat, no anonymity, testing only"
NOT_FLAGGED = "Цикл запущено зі справжніми тримачами ключів: тестові ключі не застосовуються."
BAD_SHARE = "Частину ключа не вдалося розшифрувати."
OFF = "Тестові ключі вимкнено в налаштуваннях застосунку."
NO_ANONYMITY = ("Систему призначено тримачем ключів цього циклу, тож цикл не дає жодної гарантії анонімності і призначений "
                "лише для тестування.")
SYSTEM_HOLDER = "ключі тримає система (тест)"  # shown instead of a holder picker / a holder name on a flagged cycle
TRUST_NOTE = ("Тестові ключі. На тестовому сервері або на dev адміністратор може запустити тестовий цикл, ключі якого тримає "
              "сама система замість трьох людей. Такий цикл не дає жодної гарантії анонімності, бо сервер може відкрити всі "
              "його відповіді. Попередження про це стоїть там, де ви відповідаєте, у звіті 360°, у списку й результатах пульсу "
              "та на сторінках запуску й відкриття відповідей. На робочому сервері цей режим вимкнено.")


def enabled_on(app) -> bool:
    """The deployment setting as `screens.launch.register` recorded it on the app (web.py passes settings.test_keys
    there); screens registered without it read False. Admission is still checked in full at every action."""
    return bool(getattr(app.state, "test_keys", False))


def require_admission(cycle, test_mode, dev_flag, enabled) -> None:
    """All three conditions, every time. Raises `holders.Refused`; nothing is written before this passes."""
    if not enabled:
        raise holders.Refused(OFF)
    holders.require_test_cycle(cycle, test_mode, dev_flag)  # real mode: neither flag, so always refused here


def seat_email(idx: int) -> str:
    return f"testkey-{int(idx)}@{SEAT_DOMAIN}"


def _seat_private(master_key, cycle_id, idx: int) -> bytes:
    """32 bytes bound to (master key, cycle, seat). Stable across processes; a different cycle or seat gives an unrelated key."""
    label = f"{wiring.holder_key_label_prefix()}/surveys/test_keys/seat/v1".encode("ascii")
    derived = hmac.new(master_key.encode("utf-8"), label, hashlib.sha256).digest()
    return hmac.new(derived, str(cycle_id).lower().encode("ascii") + b"\x00" + str(int(idx)).encode("ascii"),
                    hashlib.sha256).digest()


def seat_rows(master_key, cycle_id) -> list:
    """The three synthetic holder rows (public halves only) for `holders.build_keys` / `holders.launch`."""
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey
    rows = []
    for idx in range(1, SEATS + 1):
        pub = X25519PrivateKey.from_private_bytes(_seat_private(master_key, cycle_id, idx)).public_key().public_bytes(
            serialization.Encoding.Raw, serialization.PublicFormat.Raw)
        rows.append({"email": seat_email(idx), "public_key": pub, "fingerprint": hashlib.sha256(pub).hexdigest()})
    return rows


def is_flagged(conn, cycle_id) -> bool:
    row = conn.execute("SELECT test_keys FROM cycle WHERE id = %s", (cycle_id,)).fetchone()
    return bool(row and row["test_keys"])


def launch(conn, cycle_id, actor, master_key, bits) -> None:
    """Same path as a normal launch (`build_launch_keys` -> `wrap_share`), with the synthetic public keys. The flag is set in
    the launch transaction, before the draft -> launched flip (holders._launch)."""
    rows = seat_rows(master_key, cycle_id)
    keys = holders.build_keys(cycle_id, rows)
    holders.launch(conn, cycle_id, actor, rows, master_key, bits, keys, test_keys=True)


def launch_wave(conn, cycle_id, actor, master_key, bits, launch_fn) -> None:
    """A pulse wave with system-held keys: the flag, its audit row and the unchanged `repo_pulse.launch_wave` (`launch_fn`) in
    ONE transaction, the transition lock first (the same order as every status change), so a refused launch leaves no flag."""
    from veilback.core import db_guard, role_keys
    rows = seat_rows(master_key, cycle_id)
    keys = holders.build_keys(cycle_id, rows)
    signing_key = role_keys.generate_role_key(master_key, bits)  # slow: before the transaction and its lock
    with conn.transaction():
        db_guard.take_transition_lock(conn)
        if conn.execute("UPDATE cycle SET test_keys = true WHERE id = %s AND kind = 'pulse' AND status = 'draft'",
                        (cycle_id,)).rowcount != 1:
            raise holders.Refused(holders.NOT_DRAFT)
        holders.audit(conn, cycle_id, "launch_test_keys", actor, "test keys: the system holds this wave's keys, no anonymity, testing only")
        launch_fn(conn, cycle_id, actor, rows, master_key, bits, keys, signing_key=signing_key)


def unlock(conn, cycle_id, actor, master_key) -> int:
    """After the admin opened the window and the worker published its key: every seat unwraps its own share and seals it to
    the worker key, through the existing `unwrap_share` / `seal_unlock_share` / `add_share`. The worker path is unchanged.
    One transaction: all seats or none. Returns how many shares were stored now."""
    if not is_flagged(conn, cycle_id):
        raise holders.Refused(NOT_FLAGGED)
    win = conn.execute(
        "SELECT id, worker_public_key FROM unlock_window WHERE cycle_id = %s AND status = 'open' AND expires_at > now() "
        "AND worker_public_key IS NOT NULL ORDER BY opened_at DESC LIMIT 1", (cycle_id,)).fetchone()
    if win is None:
        raise holders.Refused(tr("Немає відкритого вікна з опублікованим ключем службової програми розблокування."))
    wid, worker_pub = str(win["id"]), bytes(win["worker_public_key"])
    stored = 0
    with conn.transaction():
        have = {r["idx"] for r in conn.execute("SELECT idx FROM unlock_share WHERE window_id = %s", (win["id"],)).fetchall()}
        for r in conn.execute("SELECT idx, ciphertext FROM wrapped_share WHERE cycle_id = %s ORDER BY idx", (cycle_id,)).fetchall():
            if r["idx"] in have:
                continue
            try:
                share_text = hpke.unwrap_share(_seat_private(master_key, cycle_id, r["idx"]), str(cycle_id), r["idx"], bytes(r["ciphertext"]))
            except hpke.HpkeError:  # e.g. the master key changed since launch; fixed text, no detail
                raise holders.Refused(BAD_SHARE, 409) from None
            sealed = hpke.seal_unlock_share(worker_pub, str(cycle_id), wid, r["idx"], share_text)
            repo_unlock.add_share(conn, cycle_id, win["id"], seat_email(r["idx"]), sealed, test_seat=r["idx"])
            stored += 1
        holders.audit(conn, cycle_id, "unlock_test_keys", actor, UNLOCK_NOTE)
    return stored
