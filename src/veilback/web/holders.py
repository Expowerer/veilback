"""Key holders and the launch step's SQL (RULES K1-K4, K7, K8), plus the record-only reminders. Runs as `surveys_web`.
Only PUBLIC key material is read or written here, except at launch where the freshly split shares are wrapped in
memory (veilback/core/launch_plan.py) and only ciphertext is stored. Nothing secret is logged or put in an audit detail."""
import base64
import binascii
import hashlib
import hmac
import os
import re

import psycopg

from veilback.core import cycle_kind, db_guard, launch_plan, shamir, wiring
from veilback.core.cycle_kind import is_test_cycle
from veilback.core.run_mode import REAL
from veilback.i18n import tr
from veilback.web import comment_summaries, repo_rules


NOT_DRAFT = "Цикл уже не чернетка."
NO_QUESTIONS = "У циклі немає жодного питання: додайте питання в налаштуваннях циклу."
NOT_A_HOLDER = ("Серед обраних є людина, яку не можна призначити тримачем: потрібні запис у довіднику, право тримача ключа й "
                "активний перевірений ключ. Оновіть сторінку й оберіть тримачів зі списку.")
SAME_KEY = "Двоє тримачів мають однаковий ключ. Кожен тримач має створити власний ключ."
CHANGED = "Налаштування циклу змінилися під час запуску. Перевірте їх і запустіть цикл ще раз."
BUSY = "Зараз виконується інша дія з циклами. Цикл не запущено, спробуйте ще раз за хвилину."

# The launch check of migration 0059 answers with SQLSTATE SV301 and one of these codes in DETAIL. Fixed texts, nobody is named.
LAUNCH_CHECK_SQLSTATE = "SV301"
LAUNCH_CHECK_FAILED = "Цикл не пройшов перевірку перед запуском. Нічого не запущено, зверніться до адміністратора сервера."
LAUNCH_CHECK = {
    "status": "Стан циклу змінився під час запуску. Нічого не запущено, відкрийте цикл ще раз.",
    "outside_ai": "У циклі ввімкнено обробку коментарів зовнішнім ШІ: для реального циклу її треба вимкнути в налаштуваннях циклу.",
    "questions": NO_QUESTIONS,
    "participants": "У циклі немає жодного затвердженого учасника: додайте учасників у налаштуваннях циклу.",
    "deadline": "У циклу немає дедлайну: задайте дату й час закриття в налаштуваннях циклу.",
    "holder_count": "Потрібно три різні тримачі ключа.",
    "holder_directory": "Одного з тримачів уже немає в довіднику. Оберіть іншу людину.",
    "holder_distinct": "Три частини ключа мають тримати три різні людини з трьома різними ключами.",
    "holder_admin": "Адміністратор опитувань не може бути тримачем ключа. Оберіть іншу людину.",
    "holder_scope": "Один із тримачів уже не має права тримача ключа. Оберіть іншу людину.",
    "holder_key": "Ключ одного з тримачів змінився або вже не діє. Оновіть сторінку й оберіть тримачів ще раз.",
    "shares": "Не вдалося створити всі частини ключа. Нічого не запущено, спробуйте ще раз.",
    "role_keys": "Не вдалося створити всі ключі підпису. Нічого не запущено, спробуйте ще раз.",
    "answer_key": "Не вдалося створити ключ відповідей. Нічого не запущено, спробуйте ще раз.",
    "rules": "Увімкнене правило анонімності ще не підтверджене. Його має підтвердити відповідальний за безпеку на сторінці «Система», або правило треба вимкнути.",
    "holder_hr": repo_rules.HR_HOLDERS,
}


class Refused(Exception):
    """A launch or key-registration refusal; `.message` is the plain text shown to the person, `.status` the HTTP code."""

    def __init__(self, message, status=409):
        super().__init__(message)
        self.message, self.status = message, status


# --- pure helpers
def display_fp(fingerprint: str) -> str:
    return shamir.display_fingerprint(fingerprint)


def parse_registration(body) -> tuple[bytes, str]:
    """K2: the browser's JSON {public_key_b64, fingerprint} -> (32 raw bytes, SHA-256 hex). The fingerprint is
    recomputed here, so a mismatching claim is refused."""
    if not isinstance(body, dict):
        raise Refused("Некоректний запит.", 400)
    try:
        pub = base64.b64decode(str(body.get("public_key_b64", "")), validate=True)
    except (binascii.Error, ValueError):
        raise Refused("Некоректний ключ.", 400) from None
    fp = hashlib.sha256(pub).hexdigest()
    if len(pub) != 32 or body.get("fingerprint") != fp:
        raise Refused("Некоректний ключ.", 400)
    return pub, fp


KEY_MAX_AGE_DAYS = 365  # K8/K16: holders rotate their key at least once a year


def rotation_due(verified_at, now):
    """K16: the date the holder's active key was verified when it is more than a year old (the page reminds), else None."""
    return verified_at if verified_at is not None and (now - verified_at).days > KEY_MAX_AGE_DAYS else None


def require_test_cycle(cycle, test_mode, dev_flag=False) -> None:
    """K10.1: test mode needs a TEST name; the dev flag (surveys_dev only) makes every cycle a test cycle.
    Real run mode passes neither flag (core/run_mode.py), so it always refuses here: a TEST name alone is no admission."""
    if not (test_mode or dev_flag) or not is_test_cycle(cycle["name"], dev_flag):
        raise Refused("Лише для тестових циклів")


def admission_refusal(cycle, mode, real_cycles) -> str | None:
    """The refusal text of the launch page, or None. A draft follows the launch rule (deployment setting included); a launched
    cycle follows the stored fact, so its page still opens after the setting is switched off."""
    if cycle["status"] == "draft":
        return cycle_kind.launch_refusal(cycle, mode, real_cycles)
    return cycle_kind.step_refusal(cycle, mode)


ENV_SYSTEM_PEOPLE = "SURVEYS_SYSTEM_PEOPLE"  # addresses of the people who run the installation, comma or space separated
SYSTEM_PERSON = ("Той, хто обслуговує систему, не може бути тримачем ключа чи входити до списку HR: {names}. "
                 "Оберіть іншу людину.")
NO_DEADLINE = LAUNCH_CHECK["deadline"]


def system_people(env=None) -> frozenset:
    """Lower-cased addresses from SURVEYS_SYSTEM_PEOPLE. They are refused as key holders, and the list of HR people who
    see scores refuses them too."""
    env = os.environ if env is None else env
    return frozenset(x.lower() for x in re.split(r"[,;\s]+", env.get(ENV_SYSTEM_PEOPLE) or "") if x)


def is_system_person(email) -> bool:
    return str(email or "").lower() in system_people()


def check_launch(cycle, test_mode, holder_emails, active, admins=frozenset(), allow_two=False, *, mode=None,
                 real_cycles=False) -> list[dict]:
    """K1/K3/K7 + hard rule: the launch runs only for a TEST cycle in test mode (409 «Лише для тестових циклів»),
    only from draft, and only with 3 distinct holders that each have an active (verified, not revoked) key.
    A 360 launch passes `mode` (and `real_cycles`): then `admission_refusal` decides, which is also what admits a real cycle.
    Without `mode` (the pulse launch) only the test-cycle rule applies.
    `active` = {email: row}. U3: a `surveys_admin` (`admins`, from the synced grant copy) is refused as a
    holder. `allow_two` (only the dev TEST launch, SURVEYS_DEV_TEST_LAUNCH) lets the third pick stay empty:
    2 holders, both needed at unlock (2-of-2). Returns the holder rows in index order."""
    if mode is None:
        require_test_cycle(cycle, test_mode, allow_two)  # allow_two IS the dev flag (K10.2)
    elif refusal := admission_refusal(cycle, mode, real_cycles):
        raise Refused(refusal)
    allow_two = allow_two and mode != REAL
    if cycle["status"] != "draft":
        raise Refused(NOT_DRAFT)
    emails = [e.strip().lower() for e in holder_emails]
    if allow_two and len(emails) == 3 and emails[2] == "":
        emails = emails[:2]
    n = len(emails)
    if n not in ((2, 3) if allow_two else (3,)) or "" in emails or len(set(emails)) != n:
        raise Refused("Потрібно два різні тримачі ключа." if allow_two else "Потрібно три різні тримачі ключа.", 400)
    bad = [e for e in emails if e in admins]
    if bad:
        raise Refused(tr("Адміністратор опитувань не може бути тримачем ключа: {names}.", names=", ".join(bad)), 400)
    if bad := [e for e in emails if e in system_people()]:
        raise Refused(tr(SYSTEM_PERSON, names=", ".join(bad)), 400)
    if any(e not in active for e in emails):  # no usable key, no holder right, or no longer in the directory
        raise Refused(NOT_A_HOLDER, 400)
    return [active[e] for e in emails]


NOT_INTACT = "Ключі тримачів не пройшли перевірку цілісності. Запуск скасовано."  # neutral: names no holder


def key_mac(master_key, email, fingerprint, public_key) -> bytes:
    """HMAC-SHA256 over a canonical (length-prefixed) encoding of the holder key row, keyed by a key derived
    from the master key. Written at K3 verify; a holder of only the DB credential cannot produce it."""
    derived = hmac.new(master_key.encode("utf-8"), _label("mac"), hashlib.sha256).digest()
    parts = (str(email).lower().encode("utf-8"), str(fingerprint).encode("ascii"), bytes(public_key))
    return hmac.new(derived, b"".join(len(p).to_bytes(4, "big") + p for p in parts), hashlib.sha256).digest()


def _label(kind: str) -> bytes:  # derivation label: each derived key is used for nothing else
    return f"{wiring.holder_key_label_prefix()}/surveys/holder_key/{kind}/v1".encode("ascii")




def retire_proof(master_key, email, fingerprint) -> bytes:
    """Only the web app can derive this; the DB holds just its SHA-256 (migration 0043), so surveys_web cannot
    revoke or supersede a key unless this process asks for it. Callers pass only the signed-in holder's own email."""
    derived = hmac.new(master_key.encode("utf-8"), _label("retire"), hashlib.sha256).digest()
    return hmac.new(derived, str(email).lower().encode("utf-8") + b"\x00" + str(fingerprint).encode("ascii"), hashlib.sha256).digest()


def key_intact(master_key, row) -> bool:
    """The row's MAC is present and right, and its fingerprint is the SHA-256 of its public key."""
    mac = row.get("mac")
    if mac is None:
        return False
    return (hmac.compare_digest(bytes(mac), key_mac(master_key, row["email"], row["fingerprint"], row["public_key"]))
            and hashlib.sha256(bytes(row["public_key"])).hexdigest() == row["fingerprint"])


def check_keys_intact(holder_rows, master_key) -> None:
    """K3/K7: run BEFORE build_keys. One neutral refusal, no hint which holder failed."""
    if not all(key_intact(master_key, r) for r in holder_rows):
        raise Refused(NOT_INTACT, 409)


def build_keys(cycle_id, holder_rows):
    if len({bytes(h["public_key"]) for h in holder_rows}) != len(holder_rows):
        raise Refused(SAME_KEY, 400)
    return launch_plan.build_launch_keys(str(cycle_id), [bytes(h["public_key"]) for h in holder_rows])


# --- SQL
# A key belongs to the person who registered it (holder_key.person_key, migration 0063), not to the address: whoever gets
# the address later is never shown it, offered with it, or able to retire it as their own.
MY_KEY = "person_key IS NOT DISTINCT FROM (SELECT d.person_key FROM directory d WHERE lower(d.work_email) = holder_key.email)"


def get_my_keys(conn, email):
    return conn.execute(
        "SELECT public_key, fingerprint, created_at, verified_at, revoked_at, superseded_at FROM holder_key "
        "WHERE email = lower(%s) AND revoked_at IS NULL AND " + MY_KEY + " ORDER BY created_at DESC", (email,)).fetchall()


def register_pending(conn, email, pub, fp):
    """K2: a new unverified key replaces an older unverified one; the active key stays until K3 verifies the new one."""
    with conn.transaction():
        conn.execute("DELETE FROM holder_key WHERE email = lower(%s) AND verified_at IS NULL", (email,))
        conn.execute("INSERT INTO holder_key (email, public_key, fingerprint) VALUES (lower(%s), %s, %s)", (email, pub, fp))


def pending_public_key(conn, email, fp):
    """The public key of this person's unconfirmed key with this fingerprint, or None."""
    row = conn.execute("SELECT public_key FROM holder_key WHERE email = lower(%s) AND fingerprint = %s "
                       "AND verified_at IS NULL AND revoked_at IS NULL", (email, fp)).fetchone()
    return None if row is None else bytes(row["public_key"])


def parse_proof(body) -> tuple[bytes, bytes]:
    """The browser's confirmation JSON {token_b64, response_b64} -> raw bytes; malformed input is refused (400)."""
    try:
        return (base64.b64decode(str(body.get("token_b64", "")), validate=True),
                base64.b64decode(str(body.get("response_b64", "")), validate=True))
    except (binascii.Error, ValueError, AttributeError):
        raise Refused("Некоректний запит.", 400) from None


def verify_key(conn, email, fp, master_key) -> bool:
    """K3: the browser matched the re-selected file; the key becomes the active one, stamped with its MAC.
    An older active key is only marked superseded (K8): the cycles frozen to it still need its file, see
    `needed_keys`."""
    with conn.transaction():
        pending = conn.execute("SELECT public_key FROM holder_key WHERE email = lower(%s) AND fingerprint = %s "
                               "AND verified_at IS NULL AND revoked_at IS NULL", (email, fp)).fetchone()
        if pending is None:
            return False
        for old in conn.execute("SELECT fingerprint FROM holder_key WHERE email = lower(%s) AND verified_at IS NOT NULL "
                                "AND revoked_at IS NULL AND superseded_at IS NULL AND fingerprint <> %s", (email, fp)).fetchall():
            conn.execute("UPDATE holder_key SET superseded_at = now(), retire_proof = %s WHERE email = lower(%s) AND fingerprint = %s",
                         (retire_proof(master_key, email, old["fingerprint"]), email, old["fingerprint"]))
        return conn.execute("UPDATE holder_key SET verified_at = now(), mac = %s, retire_hash = %s WHERE email = lower(%s) "
                            "AND fingerprint = %s AND verified_at IS NULL AND revoked_at IS NULL",
                            (key_mac(master_key, email, fp, pending["public_key"]),
                             hashlib.sha256(retire_proof(master_key, email, fp)).digest(), email, fp)).rowcount == 1


# K14/K15: a cycle is "open" until it is aggregated (it has reports, or its raw answers were destroyed) or ends.
OPEN_CYCLE = ("c.status IN ('launched', 'closed') AND NOT EXISTS (SELECT 1 FROM report r WHERE r.cycle_id = c.id) "
              "AND NOT EXISTS (SELECT 1 FROM published_counts p WHERE p.cycle_id = c.id AND p.destroyed > 0)")
IN_DIRECTORY = "EXISTS (SELECT 1 FROM directory d WHERE d.person_key = h.person_key)"  # U3-L: the seated PERSON not in it = has left


def revoke_keys(conn, email, master_key) -> int:
    """K8 «report leak»: every live key of this person is retired. K14: and every open cycle frozen to one of those keys is
    flagged (`holder_leak`, one row per cycle and holder). Two holders flagged on one cycle = abandoned by the job (C4)."""
    with conn.transaction():
        fps = [r["fingerprint"] for r in conn.execute(
            "SELECT fingerprint FROM holder_key WHERE email = lower(%s) AND revoked_at IS NULL AND " + MY_KEY,
            (email,)).fetchall()]
        n = 0
        for fp in fps:  # each verified key needs its own retire proof
            n += conn.execute("UPDATE holder_key SET revoked_at = now(), retire_proof = %s WHERE email = lower(%s) "
                              "AND fingerprint = %s AND revoked_at IS NULL",
                              (retire_proof(master_key, email, fp), email, fp)).rowcount
        conn.execute(
            f"""INSERT INTO holder_leak (cycle_id, email, fingerprint)
                SELECT h.cycle_id, h.email, h.fingerprint FROM cycle_holder h JOIN cycle c ON c.id = h.cycle_id
                 WHERE h.email = lower(%s) AND h.fingerprint = ANY(%s) AND {OPEN_CYCLE}
                ON CONFLICT DO NOTHING""", (email, fps))
    return n


def leak_warnings(conn, email, all_open: bool) -> list:
    """K14: open cycles with a reported leak, for surveys_hr / surveys_admin (`all_open`) and for the other holders of the
    cycle. Counts only: it does not say whose file leaked."""
    return conn.execute(
        f"""SELECT c.id AS cycle_id, c.name, count(*) AS reports FROM holder_leak l JOIN cycle c ON c.id = l.cycle_id
             WHERE {OPEN_CYCLE} AND (%s OR EXISTS (SELECT 1 FROM cycle_holder h WHERE h.cycle_id = c.id AND h.email = lower(%s)))
             GROUP BY c.id, c.name ORDER BY c.name""", (all_open, email)).fetchall()


def list_candidates(conn):
    """People with an active key (K3) who are in the directory now and are no admin, for the three launch pickers.
    `holds_scope` = this PERSON has the key-holder right (as repo_web.get_scopes reads it); a 360 launch needs it."""
    return conn.execute(
        """SELECT k.email, coalesce(d.display_name, k.email) AS name, k.public_key, k.fingerprint, k.mac,
                  EXISTS (SELECT 1 FROM directory_grant g WHERE g.person_key = d.person_key AND g.scope = 'surveys_key_holder') AS holds_scope
             FROM holder_key k JOIN directory d ON lower(d.work_email) = k.email AND d.person_key IS NOT DISTINCT FROM k.person_key
            WHERE k.verified_at IS NOT NULL AND k.revoked_at IS NULL AND k.superseded_at IS NULL
              AND NOT EXISTS (SELECT 1 FROM directory_grant g WHERE g.scope IN ('surveys_admin', 'surveys_pulse')
                                 AND (lower(g.email) = k.email OR g.person_key = d.person_key))
            ORDER BY name""").fetchall()


def admin_emails(conn) -> set:
    """U3: every `surveys_admin` or `surveys_pulse` in the synced grant copy (W4), lower-cased: the granted address and that person's current one."""
    return {r["email"] for r in conn.execute(
        """SELECT lower(email) AS email FROM directory_grant WHERE scope IN ('surveys_admin', 'surveys_pulse')
           UNION SELECT lower(d.work_email) FROM directory d JOIN directory_grant g ON g.person_key = d.person_key
                  WHERE g.scope IN ('surveys_admin', 'surveys_pulse')""").fetchall()}


def needed_keys(conn, email) -> list:
    """K8: the open cycles (launched or closed) this person is a frozen holder of, with the fingerprint of the key file
    that opens each one and whether that is their current key. The holder page shows this so a rotation never strands a cycle."""
    return conn.execute(
        """SELECT c.id AS cycle_id, c.name, c.status, h.idx, h.fingerprint,
                  EXISTS (SELECT 1 FROM holder_key k WHERE k.email = h.email AND k.fingerprint = h.fingerprint
                             AND k.verified_at IS NOT NULL AND k.revoked_at IS NULL AND k.superseded_at IS NULL) AS current
             FROM cycle_holder h JOIN cycle c ON c.id = h.cycle_id
            WHERE h.email = lower(%s) AND c.status IN ('launched', 'closed')
              AND NOT EXISTS (SELECT 1 FROM unlock_window u WHERE u.cycle_id = c.id AND u.status = 'done')  -- opened: no file needed
              AND """ + IN_DIRECTORY + " ORDER BY c.name",
        (email,)).fetchall()


def list_cycle_holders(conn, cycle_id):
    """The 3 frozen holders; `left` = no longer in the directory (U3-L warning)."""
    return conn.execute(
        """SELECT h.idx, h.email, h.fingerprint, coalesce(d.display_name, h.email) AS name, d.work_email IS NULL AS "left",
                  EXISTS (SELECT 1 FROM participant p WHERE p.cycle_id = h.cycle_id
                           AND lower(p.reviewee) IN (h.email, lower(d.work_email))) AS rated
             FROM cycle_holder h LEFT JOIN directory d
               ON CASE WHEN h.person_key IS NULL THEN lower(d.work_email) = h.email ELSE d.person_key = h.person_key END
            WHERE h.cycle_id = %s ORDER BY h.idx""", (cycle_id,)).fetchall()


NO_PARTICIPANTS = "У циклі немає учасників: спочатку додайте їх на вкладці «Люди»."
TWO_MANAGERS = ("У когось із оцінюваних два рядки «Керівник»: лишіть одного, а другого зробіть другим керівником "
                "(вкладка «Люди»).")
# a key holder who is rated in the cycle: a warning, never a refusal
RATED_HOLDER = ("Обраного тримача ключа оцінюють у цьому циклі: він бере участь у відкритті відповідей, також про себе. "
                "Краще обрати людину, яку не оцінюють.")
RATED_HOLDERS = ("Двох тримачів ключа оцінюють у цьому циклі: два тримачі разом технічно можуть відкрити всі відповіді, "
                 "також про себе. Краще обрати людей, яких не оцінюють.")
NO_FORMS = ("Когось із оцінюваних немає кому оцінити: ні самооцінки, ні керівника, ні підлеглих, ні погоджених колег. "
            "Додайте хоча б одну форму або приберіть людину (вкладка «Люди»).")
MIN_PEERS_WARN = 3
MIN_REVIEWERS_WARN = 5  # everyone who answers about a person, self not counted
LISTED = 20  # names shown in a launch warning


def readiness(conn, cycle_id) -> dict:
    """What is unfinished before a 360 launch: {"rows": all participant rows, "thin": names of reviewed people with
    under 3 approved peers, "two_managers": names with two plain manager rows (refuses the launch), "reviewees": the
    addresses of everyone rated, "together": every form about a person waits for the approval of their list,
    "none_approved": then no list is approved yet (nobody gets a letter at the launch), "no_forms": names of reviewed people nobody would fill in a form about (refuses the launch), "pending": names of reviewed people with a proposal not yet approved, "no_manager": names of
    reviewed people with no manager among the reviewers, "few": [(name, how many reviewers are missing)] of reviewed
    people with under 5 approved reviewers besides themselves, "by_hand": reviewers added by hand who cannot sign in, "free_hr": somebody of HR is not reviewed here, "rated_hr": the
    reviewed people of HR}. Names only."""
    rows = conn.execute("SELECT count(*) AS n FROM participant WHERE cycle_id = %s", (cycle_id,)).fetchone()["n"]
    cycle = conn.execute("SELECT forms_together AS together, reviewer_mode, peers_open, closes_at FROM cycle "
                         "WHERE id = %s", (cycle_id,)).fetchone()
    together = bool(cycle and cycle["together"])
    approved = {r["reviewee"] for r in conn.execute(
        "SELECT reviewee FROM peer_list WHERE cycle_id = %s AND approved_by IS NOT NULL", (cycle_id,)).fetchall()}
    people = conn.execute(
        """SELECT COALESCE(d.display_name, p.reviewee) AS name,
                  count(*) FILTER (WHERE p.role = 'peer' AND p.approved)::integer AS peers,
                  count(*) FILTER (WHERE p.role = 'peer' AND NOT p.approved)::integer AS pending,
                  bool_or(p.role = 'self') AS reviewed,
                  count(*) FILTER (WHERE p.role = 'manager' AND p.approved)::integer AS managers,
                  count(DISTINCT lower(p.reviewer)) FILTER (WHERE p.role = 'manager')::integer AS manager_rows,
                  lower(p.reviewee) AS address,
                  count(*) FILTER (WHERE p.role = 'peer')::integer AS listed,
                  count(*) FILTER (WHERE p.role <> 'self')::integer AS asked,
                  count(*) FILTER (WHERE p.role <> 'peer' AND p.approved)::integer AS forms,
                  count(*) FILTER (WHERE p.role <> 'self' AND p.approved)::integer AS reviewers
             FROM participant p LEFT JOIN directory d ON lower(d.work_email) = lower(p.reviewee)
            WHERE p.cycle_id = %s GROUP BY lower(p.reviewee), COALESCE(d.display_name, p.reviewee) ORDER BY 1""",
        (cycle_id,)).fetchall()
    from veilback.web import repo_people
    hr = conn.execute(  # nobody checks the report about themselves (0120)
        """SELECT d.display_name AS name, EXISTS (SELECT 1 FROM participant p WHERE p.cycle_id = %s AND p.role = 'self'
                                                     AND lower(p.reviewee) = lower(d.work_email)) AS rated
             FROM directory d WHERE EXISTS (SELECT 1 FROM directory_grant g WHERE g.person_key = d.person_key AND g.scope = 'surveys_hr')
            ORDER BY 1""", (cycle_id,)).fetchall()
    # where all forms go together a waiting list counts by its names (it goes out whole or not at all)
    peers, reviewers = ("listed", "asked") if together else ("peers", "reviewers")
    ready = {r["address"] for r in people if r["address"] in approved or (r["peers"] and not r["pending"])}
    return {"rows": rows, "free_hr": any(not h["rated"] for h in hr), "rated_hr": [h["name"] for h in hr if h["rated"]], "by_hand": repo_people.by_hand(conn, cycle_id), "reviewees": {r["address"] for r in people},
            "together": together,
            "none_approved": together and not any(r["address"] in ready for r in people if r["reviewed"]),
            "two_managers": [r["name"] for r in people if r["manager_rows"] > 1], "thin": [r["name"] for r in people if r["reviewed"] and r[peers] < MIN_PEERS_WARN],
            "pending": [r["name"] for r in people if r["pending"]],
            "waiting": [r["name"] for r in people if r["reviewed"] and not r["listed"] and r["address"] not in approved],
            # one undecided proposal holds the person's whole list of peers (0150), so none of them counts then. Where all
            # forms go together, nobody at all on the list and no other form = nobody could ever answer about them
            "no_forms": [r["name"] for r in people if r["reviewed"] and not (
                r["forms"] or (r["listed"] if together else r["peers"] and not r["pending"]))],
            "no_manager": [r["name"] for r in people if r["reviewed"] and not r["managers"]],
            "few": [(r["name"], MIN_REVIEWERS_WARN - r[reviewers]) for r in people
                    if r["reviewed"] and r[reviewers] < MIN_REVIEWERS_WARN],
            "types_off": types_off(conn, cycle_id), "no_deadline": bool(cycle) and cycle["closes_at"] is None}


def types_off(conn, cycle_id) -> list[str]:
    """PRT-4: the form types no question is asked for, so no such form goes out (0195). Empty while there are no
    questions at all."""
    names = {"self": "самооцінка", "manager": "керівник", "report": "підлеглі", "peer": "колеги"}
    asked = conn.execute("SELECT DISTINCT unnest(roles) AS role FROM cycle_question WHERE cycle_id = %s",
                         (cycle_id,)).fetchall()
    asked = {r["role"] for r in asked}
    return [tr(label) for role, label in names.items() if asked and role not in asked]


def question_count(conn, cycle_id) -> int:
    return conn.execute("SELECT count(*) AS n FROM cycle_question WHERE cycle_id = %s", (cycle_id,)).fetchone()["n"]


def check_real_cycle(conn, cycle) -> None:
    """What a real cycle needs beyond the holder rules. Checked before the slow key generation; migration 0059 checks it again
    at commit."""
    summaries = bool(cycle["free_text"] and cycle["ai_paraphrase"]) and repo_rules.summaries_on(conn, cycle["id"])
    if cycle["ai_paraphrase"] and not summaries:
        raise Refused(LAUNCH_CHECK["outside_ai"])
    if cycle["free_text"] and not summaries:  # nothing can rewrite a real cycle's comments yet, so nobody would read them
        raise Refused(REAL_NO_AI if repo_rules.summaries_on(conn, cycle["id"]) else REAL_NO_TEXT, 400)
    if not conn.execute("SELECT EXISTS (SELECT 1 FROM participant WHERE cycle_id = %s AND approved) AS yes",
                        (cycle["id"],)).fetchone()["yes"]:
        raise Refused(LAUNCH_CHECK["participants"], 400)
    if cycle.get("closes_at") is None:  # before the slow key generation; 0199 checks it again
        raise Refused(NO_DEADLINE, 400)


def audit(conn, cycle_id, action, actor, detail=None):
    conn.execute("INSERT INTO cycle_audit (cycle_id, action, actor, detail) VALUES (%s, %s, %s, %s)",
                 (cycle_id, action, actor, detail))


def _launch_row(conn, cycle_id, lock=""):
    return conn.execute("SELECT status, name, kind, real_run, test_keys, trial_owner FROM cycle WHERE id = %s" + lock, (cycle_id,)).fetchone()


REAL_NO_TEXT = ("Справжній цикл з коментарями чи відкритими питаннями поки не запускається: текст потрапляє у звіт лише "
                "переписаним ШІ, а для справжніх циклів переписування недоступне. Вимкніть «Вільний текст (коментарі)» "
                "в налаштуваннях циклу й приберіть відкриті питання.")
REAL_NO_AI = ("У справжньому циклі коментарі потрапляють у звіт лише через ШІ. Увімкніть «ШІ переписує коментарі» "
              "в налаштуваннях циклу або вимкніть «Коментарі у формі».")
APPROVER_GONE = ("Людини, яка затверджує колег, уже немає в довіднику. "
                 "Оберіть іншу в налаштуваннях циклу та запустіть ще раз.")
OPEN_NEEDS_TEXT = ("У циклі є відкрите питання, а вільний текст вимкнено. Увімкніть «Вільний текст (коментарі)» в "
                   "налаштуваннях циклу або видаліть відкрите питання.")


def launch(conn, cycle_id, actor, holder_rows, master_key, bits, keys, test_keys=False, real_run=False) -> None:
    """The role signing keys take a minute or more, so they are made first, with no transaction and no lock held; they live only
    in this call, so a refused launch drops them. Then one transaction: the role keys, the answer key's public half, the frozen
    holders (K7), the 3 wrapped shares
    (K4), the status flip and an audit row. The draft -> launched flip is guarded in SQL, so a double click writes nothing twice.
    `test_keys` (only veilback.web.testkeys.launch, after its admission checks) also flags the cycle (migration 0057).
    `real_run` (only the launch screen in real mode) stores the fact every later step follows; the database then checks the whole
    launch at commit (migration 0059)."""
    from veilback.web import repo_web
    seen = _launch_row(conn, cycle_id)
    if seen is None or seen["status"] != "draft":
        raise Refused(NOT_DRAFT)
    if conn.execute("SELECT 1 FROM cycle WHERE id = %s AND kind = '360' AND closes_at IS NULL", (cycle_id,)).fetchone():
        raise Refused(NO_DEADLINE, 400)  # before the slow keys: every 360 draft launches with the new rules (0190)
    if problem := comment_summaries.launch_problem(conn, cycle_id):
        raise Refused(problem, 400)
    if real_run:  # before the slow keys; 0325 checks both again at commit
        if names := repo_rules.unconfirmed(conn):
            raise Refused(repo_rules.refusal(LAUNCH_CHECK["rules"], names), 400)
        if repo_rules.hr_holders(conn, holder_rows) > 1:
            raise Refused(LAUNCH_CHECK["holder_hr"], 400)
    signing_keys = repo_web.generate_role_keys(master_key, bits)
    try:
        _launch(conn, cycle_id, actor, holder_rows, signing_keys, keys, repo_web, seen, test_keys, real_run)
    except psycopg.errors.CheckViolation as e:  # the cycle_holder trigger (migration 0024): a surveys_admin was named (U3)
        if "rule U3" not in str(e):
            raise
        raise Refused("Адміністратор опитувань не може бути тримачем ключа.", 400) from None
    except psycopg.errors.LockNotAvailable:  # another cycle transition held the lock too long
        raise Refused(BUSY, 503) from None
    except psycopg.Error as e:
        if e.sqlstate != LAUNCH_CHECK_SQLSTATE:
            raise
        raise Refused(LAUNCH_CHECK.get(e.diag.message_detail, LAUNCH_CHECK_FAILED)) from None


def _launch(conn, cycle_id, actor, holder_rows, signing_keys, keys, repo_web, seen, test_keys, real_run) -> None:
    with conn.transaction():
        db_guard.take_transition_lock(conn)
        row = _launch_row(conn, cycle_id, " FOR UPDATE")
        if row is None or row["status"] != "draft":  # the row lock makes a double click wait, then refuse here
            raise Refused(NOT_DRAFT)
        if row != seen:  # what the admission read (name, kind, flags) changed while the keys were made
            raise Refused(CHANGED)
        if row["kind"] == "360" and row["trial_owner"] is None:  # a trial has no access page (0231); the decisions about access as they are now, under the lock: they may have been changed
            from veilback.web import access  # access reads this module
            if refusal := access.launch_refusal(conn, cycle_id, actor):
                raise Refused(refusal)
        # both launch ways: the approver named at save may have left the directory since
        if conn.execute("SELECT 1 FROM cycle c WHERE c.id = %s AND c.reviewer_mode = 'approver' AND NOT EXISTS "
                        "(SELECT 1 FROM directory d WHERE lower(d.work_email) = lower(c.peer_approver))",
                        (cycle_id,)).fetchone():
            raise Refused(APPROVER_GONE)
        if conn.execute("SELECT 1 FROM cycle c JOIN cycle_question q ON q.cycle_id = c.id WHERE c.id = %s "
                        "AND NOT q.scored AND NOT c.free_text", (cycle_id,)).fetchone():  # 0075 repeats this
            raise Refused(OPEN_NEEDS_TEXT, 400)
        if real_run and conn.execute("SELECT 1 FROM cycle WHERE id = %s AND free_text "
                                     "AND NOT (ai_paraphrase AND rule_on(id, 'comments_summary'))", (cycle_id,)).fetchone():
            raise Refused(REAL_NO_AI if repo_rules.summaries_on(conn, cycle_id) else REAL_NO_TEXT, 400)  # again under the row lock: the draft may have been saved since the check
        if test_keys:  # fixed from here on (the 0057 trigger); the audit row is the visible record of the choice
            conn.execute("UPDATE cycle SET test_keys = true WHERE id = %s", (cycle_id,))
            audit(conn, cycle_id, "launch_test_keys", actor, "test keys: the system holds this cycle's keys, no anonymity, testing only")
        repo_web.store_role_keys(conn, cycle_id, signing_keys)
        conn.execute("INSERT INTO cycle_key (cycle_id, hpke_public_key, hpke_fingerprint) VALUES (%s, %s, %s)",
                     (cycle_id, keys.hpke_public_key, keys.hpke_fingerprint))
        conn.execute("UPDATE cycle SET status = 'launched', launched_at = now(), real_run = %s WHERE id = %s", (real_run, cycle_id))
        if conn.execute("SELECT 1 FROM cycle WHERE id = %s AND owner_rules AND closes_at IS NULL", (cycle_id,)).fetchone():
            raise Refused(NO_DEADLINE, 400)  # the new rules (0190) have one deadline for everybody
        if conn.execute("SELECT 1 FROM participant s WHERE s.cycle_id = %(c)s AND s.role = 'self' AND NOT EXISTS (SELECT 1 "
                        "FROM participant p WHERE p.cycle_id = s.cycle_id AND lower(p.reviewee) = lower(s.reviewee) "
                        "AND p.approved) AND NOT EXISTS (SELECT 1 FROM held_form h WHERE h.cycle_id = s.cycle_id "
                        "AND h.reviewee = lower(s.reviewee)) AND NOT EXISTS (SELECT 1 FROM participant p JOIN cycle c "
                        "ON c.id = p.cycle_id WHERE p.cycle_id = s.cycle_id AND lower(p.reviewee) = lower(s.reviewee) "
                        "AND p.role = 'peer' AND c.owner_rules AND c.forms_together)",
                        {"c": cycle_id}).fetchone():  # as it is after the lists were held (0150, 0195)
            raise Refused(NO_FORMS)
        for idx, h in enumerate(holder_rows, 1):
            conn.execute("INSERT INTO cycle_holder (cycle_id, idx, email, public_key, fingerprint) "
                         "VALUES (%s, %s, %s, %s, %s)", (cycle_id, idx, h["email"], h["public_key"], h["fingerprint"]))
        for idx, ciphertext in keys.wrapped:
            conn.execute("INSERT INTO wrapped_share (cycle_id, idx, ciphertext) VALUES (%s, %s, %s)",
                         (cycle_id, idx, ciphertext))
        # J5/V4: the aggregate job updates this row; web may insert the cycle id only (0027), counts start at 0
        conn.execute("INSERT INTO published_counts (cycle_id) VALUES (%s) ON CONFLICT (cycle_id) DO NOTHING", (cycle_id,))
        audit(conn, cycle_id, "launch", actor, f"{'real' if real_run else 'test'} launch, {len(holder_rows)} holders")


# --- reminders (record-only)
def record_reminders(conn, cycle_id, actor, now=None) -> bool:
    """K9/X7: queue ONE all-participants reminder for the next 10:00 Kyiv workday slot, at most once per cycle per Kyiv
    day. The sender container expands it into mail at the slot; nothing is sent here and no count is computed.
    Returns False when today's request already exists."""
    from datetime import datetime, timezone
    from veilback.core import notify
    now = now or datetime.now(timezone.utc)
    with conn.transaction():
        queued = conn.execute(
            "INSERT INTO notify_request (cycle_id, requested_day, slot, requested_by) VALUES (%s, %s, %s, %s) "
            "ON CONFLICT DO NOTHING", (cycle_id, notify.today_kyiv(now), notify.next_slot(now), actor)).rowcount
        if queued:
            audit(conn, cycle_id, "remind", actor, "queued for the next slot")
    return bool(queued)
