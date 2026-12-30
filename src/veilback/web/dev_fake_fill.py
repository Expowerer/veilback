"""Dev-only fake fill (RULES Q10): on the dev environment HR runs a prod-like cycle with real directory
people, and the RESULTS are fake. This fills a launched cycle with generated answers for a share of its still-open
assignments through the REAL participant path: blind ballot issuance (issue_ballot), the HPKE-encrypted v2 answer, the
relay's own `POST /b/submit` over HTTP (its checks, batching and shuffled writes stay), then the same done flag as the
/done route. Nothing here reads, logs or shows an answer; the web role has no privilege on the answer tables.
Scores are random but plausible (one bias per reviewee, so the reports differ); comments come from a small canned list."""
import base64
import json
import logging
import math
import os
import random
import threading
import urllib.error
import urllib.request

from cryptography.hazmat.primitives import serialization

from veilback.web import issuance, repo_pulse, repo_web
from veilback.core import blind_ballot
from veilback.core.run_mode import DEV, TEST, require_mode
from veilback.core.answer_schema import SALT_BYTES, SCHEMA_VERSION, pad_plaintext
from veilback.core.hpke import encrypt_answer
from veilback.core import pulse_schema

log = logging.getLogger("surveys.dev_fake_fill")

SHARES = (30, 70, 100)
DEFAULT_SHARE = 70
DEFAULT_RELAY_URL = "http://surveys-relay:8091/b/submit"
ENV_RELAY_URL = "SURVEYS_RELAY_URL"
ACTION = "dev_fake_fill"
COMMENTS = (
    "Дуже надійний колега, на нього можна покластися.",
    "Добре комунікує і вчасно ділиться статусом.",
    "Іноді не вистачає ініціативи на нових задачах.",
    "Сильна експертиза, охоче допомагає іншим.",
    "Хотілося б більше зворотного звʼязку по результатах роботи.",
    "Стабільна якість і передбачуваний результат.",
    "Варто краще планувати терміни.",
    "Приємно працювати разом, дякую за підтримку.",
)
COMMENT_CHANCE = 0.4  # the rest of the comment boxes stay empty
OPEN_ANSWERS = (  # the open question of a pulse wave: every filled person writes one, so a small test group sees the list
    "Залишити гнучкий графік.",
    "Хотілося б частіше чути про плани компанії.",
    "Варто скоротити кількість зустрічей.",
    "Подобається команда, нічого не міняв би.",
    "Потрібно більше часу на навчання.",
    "Зробити процеси погодження простішими.",
)

_running: set = set()
_last: dict = {}  # cycle id -> the counts of the last finished fill of this process
_lock = threading.Lock()


def target_count(total: int, done: int, share: int) -> int:
    """How many MORE assignments to fill so that `share` % of all approved ones are done (a second press only tops up)."""
    return max(0, min(total, math.ceil(total * share / 100)) - done)


def make_answers(rng: random.Random, questions, bias: float) -> list:
    """One answer per question: a 1-5 score around a per-reviewee level, and sometimes a canned comment."""
    out = []
    for q in questions:
        scored = q.get("scored", True)
        score = max(1, min(5, round(3.4 + bias + rng.gauss(0, 0.8)))) if scored else None
        a = {"q": q["question_id"], "score": score}
        if q["has_comment"] and (not scored or rng.random() < COMMENT_CHANCE):  # an open question is its comment
            a["comment"] = rng.choice(COMMENTS)
        out.append(a)
    return out


def plan(conn, cycle_id, share: int, rng: random.Random | None = None) -> list:
    """The still-open approved assignments to fill, chosen at random: [{reviewer, reviewee, role}, ...]."""
    rng = rng or random.Random()
    # an outside reviewer (0069) answers for themselves: no ballot exists for them without their own consent
    rows = conn.execute("SELECT p.reviewer, p.reviewee, p.role, p.done FROM participant p WHERE p.cycle_id = %s "
                        "AND p.approved AND NOT EXISTS (SELECT 1 FROM external_reviewer e WHERE "
                        "e.cycle_id = p.cycle_id AND e.email = lower(p.reviewer))", (cycle_id,)).fetchall()
    open_rows = [{"reviewer": r["reviewer"], "reviewee": r["reviewee"], "role": r["role"]} for r in rows if not r["done"]]
    need = target_count(len(rows), len(rows) - len(open_rows), share)
    return rng.sample(open_rows, min(need, len(open_rows)))  # a random order too: no pattern in the write order


def plan_others(conn, cycle_id, rng: random.Random | None = None) -> list:
    """Every open approved assignment of the people who have not answered anything themselves: a reviewer with one done
    form or one issued ballot is left alone altogether (their answers are real; an issued ballot cannot be replaced)."""
    rng = rng or random.Random()
    rows = conn.execute(
        """SELECT p.reviewer, p.reviewee, p.role FROM participant p
            WHERE p.cycle_id = %s AND p.approved AND NOT p.done AND NOT p.declined
              AND NOT form_cancelled(p.cycle_id, p.reviewee, p.reviewer, p.role)
              AND NOT EXISTS (SELECT 1 FROM participant d WHERE d.cycle_id = p.cycle_id AND d.done
                               AND lower(d.reviewer) = lower(p.reviewer))
              AND NOT EXISTS (SELECT 1 FROM issuance i WHERE i.cycle_id = p.cycle_id
                               AND lower(i.reviewer) = lower(p.reviewer))""", (cycle_id,)).fetchall()
    rows = [{"reviewer": r["reviewer"], "reviewee": r["reviewee"], "role": r["role"]} for r in rows]
    return rng.sample(rows, len(rows))


def audit_others(conn, cycle_id, actor, count) -> None:
    conn.execute("INSERT INTO cycle_audit (cycle_id, action, actor, detail) VALUES (%s, %s, lower(%s), %s)",
                 (cycle_id, ACTION, actor, f"за тих, хто не відповідав: форм {count}"))


def last_result(cycle_id) -> dict | None:
    with _lock:
        return None if cycle_id in _running else _last.get(cycle_id)


def audit(conn, cycle_id, actor, share, count) -> None:
    conn.execute("INSERT INTO cycle_audit (cycle_id, action, actor, detail) VALUES (%s, %s, lower(%s), %s)",
                 (cycle_id, ACTION, actor, f"частка {share}%, форм: {count}"))


def post_relay(body: bytes) -> str:
    """The relay's `POST /b/submit`, URL read at call time. Returns its status word ('stored', 'already_stored',
    'not_accepted', 'unavailable'); the body is never logged."""
    url = os.environ.get(ENV_RELAY_URL) or DEFAULT_RELAY_URL
    if not url.startswith(("http://", "https://")):
        raise ValueError("relay url must be http(s)")
    req = urllib.request.Request(url, data=body, headers={"Content-Type": "application/json"}, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:  # nosemgrep: scheme checked above, URL from our own env
            return str(json.loads(resp.read()).get("status", "unavailable"))
    except urllib.error.HTTPError as exc:
        try:
            return str(json.loads(exc.read()).get("status", "unavailable"))
        except ValueError:
            return "unavailable"


def _b64(raw: bytes) -> str:
    return base64.b64encode(raw).decode("ascii")


def load_context(conn, cycle_id) -> dict:
    hpke = conn.execute("SELECT hpke_public_key FROM cycle_key WHERE cycle_id = %s", (cycle_id,)).fetchone()
    keys = conn.execute("SELECT role, sign_public_key FROM cycle_role_key WHERE cycle_id = %s", (cycle_id,)).fetchall()
    questions = conn.execute("SELECT question_id, has_comment, roles, scored FROM cycle_question WHERE cycle_id = %s ORDER BY position",
                             (cycle_id,)).fetchall()
    if hpke is None or not questions or {r["role"] for r in keys} != set(blind_ballot.ROLES):
        raise RuntimeError("the cycle has no keys or questions")
    return {"hpke": bytes(hpke["hpke_public_key"]), "questions": questions,
            "keys": {r["role"]: serialization.load_der_public_key(bytes(r["sign_public_key"])) for r in keys}}


def fill_one(conn, ctx, master_key, cycle_id, a, bias, rng, post=post_relay, repo=repo_web) -> str:
    """One assignment through the real path. Returns the relay's status word; the done flag is set only when it stored."""
    cid, reviewee, role = str(cycle_id), a["reviewee"], a["role"]
    pk = ctx["keys"][blind_ballot.key_role(role)]
    ballot = blind_ballot.blind(pk, blind_ballot.prepare(blind_ballot.ballot_message(cid, reviewee, role)),
                                blind_ballot.ballot_info(cid, reviewee, role))
    sig_b64 = issuance.issue_ballot(conn, master_key, cycle_id, a["reviewer"], reviewee, role, _b64(ballot.blinded_msg), repo)
    sig = blind_ballot.finalize(pk, ballot, base64.b64decode(sig_b64))
    salt = rng.randbytes(SALT_BYTES)
    plain = json.dumps({"v": SCHEMA_VERSION, "reviewee": reviewee, "role": role, "salt": _b64(salt), "attempt": 0,
                        "answers": make_answers(rng, [q for q in ctx["questions"] if blind_ballot.key_role(role) in q["roles"]], bias)},
                       separators=(",", ":")).encode()  # as the browser writes it: the same padding bucket
    body = json.dumps({"cycle_id": cid, "reviewee": reviewee, "role": role, "salt": _b64(salt),
                       "message": _b64(ballot.message), "signature": _b64(sig),
                       "ciphertext": _b64(encrypt_answer(ctx["hpke"], cid, pad_plaintext(plain)))}).encode()
    status = post(body)
    if status in ("stored", "already_stored"):
        repo.mark_done(conn, cycle_id, a["reviewer"], reviewee, role)
    return status


def run_fill(conn, master_key, cycle_id, todo, rng=None, post=post_relay, repo=repo_web) -> dict:
    """Fill `todo` one by one; a refused or failed one is counted and skipped (the log carries counts and error type
    names only)."""
    rng = rng or random.Random()
    ctx = load_context(conn, cycle_id)
    bias: dict = {}
    counts = {"filled": 0, "skipped": 0}
    for a in todo:
        b = bias.setdefault(a["reviewee"].lower(), rng.uniform(-1.0, 1.0))
        try:
            ok = fill_one(conn, ctx, master_key, cycle_id, a, b, rng, post, repo) in ("stored", "already_stored")
        except Exception as exc:  # AlreadyIssued (a real person started it), BadMessage, a relay hop failure...
            log.warning("fake fill: one assignment skipped: %s", type(exc).__name__)
            ok = False
        counts["filled" if ok else "skipped"] += 1
    return counts


def plan_wave(conn, cycle_id) -> list:
    """Everyone in the frozen audience of a pulse wave who has not taken a ballot: [{email, seg_label}]. A person with a
    ballot is left alone (their answer is real, and a ballot cannot be replaced)."""
    rows = conn.execute(
        """SELECT DISTINCT ON (a.person_key) d.work_email, a.seg_label FROM pulse_audience a
             JOIN directory d ON d.person_key = a.person_key
            WHERE a.cycle_id = %s AND d.work_email IS NOT NULL
              AND NOT EXISTS (SELECT 1 FROM pulse_issuance i WHERE i.cycle_id = a.cycle_id AND i.person_key = a.person_key)
            ORDER BY a.person_key, d.work_email""", (cycle_id,)).fetchall()
    return [{"email": r["work_email"], "seg_label": r["seg_label"]} for r in rows]


def pulse_plaintext(rng: random.Random, questions, salt: bytes, seg: dict, bias: float) -> bytes:
    """The payload v1-pulse exactly as the browser writes it (static/js/pulse_form.js buildPulseAnswer)."""
    answers, open_question = [], False
    for q in questions:
        if q["scale"] == pulse_schema.TEXT_SCALE:
            open_question = True
            continue
        lo, hi = pulse_schema.SCALES[q["scale"]]
        mid = 7.5 if q["scale"] == "nps11" else 3.5
        answers.append({"q": q["code"], "score": max(lo, min(hi, round(mid + bias * (hi - lo) / 4 + rng.gauss(0, 1))))})
    doc = {"v": pulse_schema.SCHEMA_VERSION, "kind": pulse_schema.KIND, "salt": _b64(salt), "attempt": 0,
           "answers": answers, "seg": seg}
    if open_question:
        doc["text"] = rng.choice(OPEN_ANSWERS)
    plain = json.dumps(doc, separators=(",", ":"), ensure_ascii=False).encode()
    return plain.ljust(pulse_schema.TEXT_PAD_BYTES) if open_question else plain


def run_wave_fill(conn, master_key, cycle_id, todo, rng=None, post=post_relay) -> dict:
    """One ballot per person of `todo` through the real path: the one issuance row and blind signature
    (repo_pulse.issue_ballot), the encrypted answer, the relay's `POST /b/submit`. Counts and error type names only."""
    rng = rng or random.Random()
    cid, target, role = str(cycle_id), pulse_schema.PULSE_TARGET, repo_pulse.PULSE_ROLE
    key = conn.execute("SELECT sign_public_key FROM cycle_role_key WHERE cycle_id = %s AND role = %s",
                       (cycle_id, role)).fetchone()
    hpke = conn.execute("SELECT hpke_public_key FROM cycle_key WHERE cycle_id = %s", (cycle_id,)).fetchone()
    if key is None or hpke is None:
        raise RuntimeError("the wave has no keys")
    pk = serialization.load_der_public_key(bytes(key["sign_public_key"]))
    questions = repo_pulse.wave_questions(conn, cycle_id)
    dim = repo_pulse.get_wave(conn, cycle_id)["seg_dim"]
    bias: dict = {}  # one level per group, so the departments of a sample differ
    counts = {"filled": 0, "skipped": 0}
    for person in todo:
        try:
            ballot = blind_ballot.blind(pk, blind_ballot.prepare(blind_ballot.ballot_message(cid, target, role)),
                                        blind_ballot.ballot_info(cid, target, role))
            sig_b64 = repo_pulse.issue_ballot(conn, master_key, cycle_id, person["email"], _b64(ballot.blinded_msg))
            sig = blind_ballot.finalize(pk, ballot, base64.b64decode(sig_b64))
            salt, label = rng.randbytes(SALT_BYTES), person["seg_label"]
            plain = pulse_plaintext(rng, questions, salt, {dim: label} if label else {},
                                    bias.setdefault(label, rng.uniform(-0.8, 0.8)))
            body = json.dumps({"cycle_id": cid, "reviewee": target, "role": role, "salt": _b64(salt),
                               "message": _b64(ballot.message), "signature": _b64(sig), "ciphertext": _b64(
                                   encrypt_answer(bytes(hpke["hpke_public_key"]), cid, pad_plaintext(plain)))}).encode()
            ok = post(body) in ("stored", "already_stored")
        except Exception as exc:  # AlreadyIssued (the person just started), a relay hop failure...
            log.warning("fake fill: one ballot skipped: %s", type(exc).__name__)
            ok = False
        counts["filled" if ok else "skipped"] += 1
    return counts


def start_background(connect, master_key, cycle_id, todo, run=None, modes=(DEV,)) -> bool:
    """Run the fill in a daemon thread with its own connection. False when this cycle is already being filled.
    Refuses (RunModeError) outside `modes`: the 360 fill is dev only, the pulse fill (`run=run_wave_fill`) test and dev;
    a real process never fake-fills."""
    if not set(modes) <= {DEV, TEST}:
        raise ValueError("a real process never fake-fills")
    require_mode(modes, what="dev fake fill")
    with _lock:
        if cycle_id in _running:
            return False
        _running.add(cycle_id)

    def work():
        try:
            with connect() as conn:
                counts = (run or run_fill)(conn, master_key, cycle_id, todo)
            with _lock:
                _last[cycle_id] = counts
            log.info("fake fill finished: %s", counts)
        except Exception as exc:
            log.error("fake fill failed: %s", type(exc).__name__)
        finally:
            with _lock:
                _running.discard(cycle_id)

    threading.Thread(target=work, name="dev-fake-fill", daemon=True).start()
    return True


def is_running(cycle_id) -> bool:
    with _lock:
        return cycle_id in _running
