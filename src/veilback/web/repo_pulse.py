"""SQL and pure helpers of the pulse screens (slice 1). Runs as `surveys_web`: it sees the roster (person keys only, no
address, no time) and the result rows; it never reads a submission. Nothing here names a person in an output, and no
function returns a list of people (design P13, P14)."""
import base64
import binascii
import hashlib
import hmac
import json
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

import psycopg

from veilback.core import db_guard, notify, people as people_rules, role_keys
from veilback.core.blind_ballot import BallotError, ballot_info, pulse_keyset_code
from veilback.core.pulse_aggregate import K_DELTA, K_SEG, K_THEME, K_TOTAL, Agree, Enps, QuestionTotal, WaveResult
from veilback.core.directory import TENURE_BANDS
from veilback.core.pulse_schema import PULSE_TARGET, SEG_DIM, SEG_DIMS, TEXT_SCALE
from veilback.i18n import tr
from veilback.web import issuance, repo_people
from veilback.web.holders import audit

MIN_OPEN_WORKDAYS = 3  # P19
TOTAL = "total"
PULSE_ROLE = "pulse"  # the one signing-key role of a wave (core BALLOT_ROLES); its target is core PULSE_TARGET
# The fixed catalogue (slice 1, decision D8): code -> scale is what a wave freezes; the texts live here, in code.
QUESTION_TEXT = {
    "enps": "Наскільки ймовірно, що ви порекомендуєте {org} як місце роботи другу чи колезі?",
    "impact": "Я розумію, як моя робота впливає на результати компанії",
    "resources": "Мені вистачає ресурсів і часу для якісної роботи",
    "voice": "Я можу відкрито говорити про проблеми з керівником",
    "open": "Що варто змінити чи зберегти в компанії?",
}
OPEN_CODE = "open"  # the one optional open question; its wording is fixed like the rest of the catalogue
CATALOGUE = {
    "enps": {"name": "eNPS", "text": "Одне питання 0-10", "questions": (("enps", "nps11"),)},
    "monthly": {"name": "Пульс місяця", "text": "eNPS + 3 питання залученості 1-5 (відкрите питання додається до хвилі окремо)",
                "questions": (("enps", "nps11"), ("impact", "agree5"), ("resources", "agree5"), ("voice", "agree5"))},
}
NO_DEPARTMENT = "Без підрозділу"  # the one label of a null or blank department: labels partition the audience
NOT_SPECIFIED = "Не вказано"  # no location / no date of joining in the source
NONE_DIM = "none"
DIMENSIONS = {NONE_DIM: "Без розбивки", "department": "Підрозділ", "location": "Локація", "tenure": "Стаж роботи"}
# Fixed SQL per dimension (never built from input): the person's label, with the label of those who have no value.
_LABEL_SQL = {
    "department": ("coalesce(nullif(btrim(left(btrim(department), 200)), ''), %s)", NO_DEPARTMENT),
    "location": ("coalesce(nullif(btrim(left(btrim(location), 200)), ''), %s)", NOT_SPECIFIED),
    "tenure": ("coalesce(tenure_band, %s)", NOT_SPECIFIED),
}
THRESHOLDS = (("k_total", K_TOTAL), ("k_seg", K_SEG), ("k_theme", K_THEME), ("k_delta", K_DELTA))  # shown as text, never inputs


AUDIENCES = {"all": "Уся компанія", "departments": "Обрані відділи", "people": "Окремі люди"}
MAX_SHOWN_UNMATCHED = 10


class Refused(Exception):
    def __init__(self, message, status=409):
        super().__init__(message)
        self.message, self.status = message, status


# --- pure
def min_close_date(today: date, n: int = MIN_OPEN_WORKDAYS) -> date:
    d = today
    while n:
        d += timedelta(days=1)
        n -= notify.is_workday(d)
    return d


def earliest_close(today: date, real: bool = True) -> date:
    """P19: at least 3 working days ahead for real answers; a test or dev wave may close from tomorrow."""
    return min_close_date(today) if real else today + timedelta(days=1)


def parse_close_date(raw, today: date, real: bool = True) -> date:
    """P19: a YYYY-MM-DD date not before `earliest_close`."""
    try:
        d = date.fromisoformat(str(raw).strip())
    except ValueError:
        raise Refused(tr("Вкажіть дату закриття."), 400) from None
    first = earliest_close(today, real)
    if d < first:
        why = tr("Опитування має бути відкрите щонайменше {days} робочі дні", days=MIN_OPEN_WORKDAYS) if real else tr("Дата закриття має бути в майбутньому")
        raise Refused(tr("{why}: найраніша дата {day}.", why=why, day=f"{first:%d.%m.%Y}"), 400)
    return d


def wave_result_from_payload(p: dict) -> WaveResult:
    """The `dim = label = 'total'` payload of pulse_result: {received, questions: [{code, scale, shown, enps|agree}]}."""
    qs = []
    for q in p["questions"]:
        e, a = q.get("enps"), q.get("agree")
        qs.append(QuestionTotal(q["code"], q["scale"], bool(q["shown"]), Enps(**e) if e else None,
                                Agree(a["n"], a["mean"], {int(k): v for k, v in a["distribution"].items()}) if a else None))
    return WaveResult(int(p["received"]), tuple(qs))


def shown_cells(res: WaveResult) -> list[tuple[str, str, object]]:
    """The one list of cells the results page and the CSV both show: (question, metric, value). A hidden question has
    none. Counts and rounded figures only."""
    out: list[tuple[str, str, object]] = [("", "received", res.received)]
    for q in res.questions:
        if not q.shown:
            continue
        if q.enps is not None:
            e = q.enps
            out += [(q.code, m, v) for m, v in (("n", e.n), ("score", e.score), ("promoters", e.promoters),
                                                 ("passives", e.passives), ("detractors", e.detractors))]
        elif q.agree is not None:
            out += [(q.code, "n", q.agree.n), (q.code, "mean", q.agree.mean)]
            out += [(q.code, f"count_{i}", q.agree.distribution.get(i, 0)) for i in range(1, 6)]
    return out


# --- series and waves (drafting)
def person_key(conn, email):
    row = conn.execute("SELECT person_key FROM directory WHERE lower(work_email) = lower(%s)", (email,)).fetchone()
    return row["person_key"] if row else None


def create_series(conn, name, template_code, created_by) -> str:
    if template_code not in CATALOGUE:
        raise Refused(tr("Оберіть шаблон із каталогу."), 400)
    name = (name or "").strip()
    if not 1 <= len(name) <= 200:
        raise Refused(tr("Вкажіть назву (до 200 символів)."), 400)
    return conn.execute("INSERT INTO pulse_series (name, template_code, created_by) VALUES (%s, %s, %s) RETURNING id",
                        (name, template_code, created_by)).fetchone()["id"]


def list_series(conn):
    return conn.execute(
        """SELECT s.id, s.name, s.template_code, (SELECT count(*) FROM pulse_wave w WHERE w.series_id = s.id)::integer AS waves
             FROM pulse_series s ORDER BY s.name, s.id""").fetchall()


def get_series(conn, series_id):
    return conn.execute("SELECT id, name, template_code FROM pulse_series WHERE id = %s", (series_id,)).fetchone()


_WAVE = """SELECT w.cycle_id, w.series_id, w.wave_no, w.closes_on, w.audience_count, c.name, c.status, w.seg_dim,
                  w.audience_kind, c.test_keys,
                  EXISTS (SELECT 1 FROM pulse_wave_question q WHERE q.cycle_id = w.cycle_id AND q.scale = 'text') AS open_question,
                  (SELECT count(*) FROM pulse_issuance i WHERE i.cycle_id = w.cycle_id)::integer AS issued_live,
                  p.issued AS issued_final, p.received, coalesce(p.destroyed, 0) AS destroyed, p.abandon_reason,
                  EXISTS (SELECT 1 FROM pulse_result r WHERE r.cycle_id = w.cycle_id) AS aggregated
             FROM pulse_wave w JOIN cycle c ON c.id = w.cycle_id AND c.kind = 'pulse'
             LEFT JOIN published_counts p ON p.cycle_id = w.cycle_id"""


def list_waves(conn, series_id):
    return conn.execute(_WAVE + " WHERE w.series_id = %s ORDER BY w.wave_no", (series_id,)).fetchall()


def get_wave(conn, cycle_id):
    return conn.execute(_WAVE + " WHERE w.cycle_id = %s", (cycle_id,)).fetchone()


def wave_questions(conn, cycle_id):
    return conn.execute("SELECT position, question_code AS code, scale FROM pulse_wave_question WHERE cycle_id = %s "
                        "ORDER BY position", (cycle_id,)).fetchall()


def department_counts(conn) -> list:
    """The departments of the directory with the number of people a wave could ask in each."""
    label_sql, no_value = _LABEL_SQL["department"]
    return conn.execute("SELECT " + label_sql + " AS label, count(*)::integer AS n FROM directory "
                        "WHERE person_key IS NOT NULL GROUP BY 1 ORDER BY 1", (no_value,)).fetchall()


def audience_picks(conn, kind, departments=(), people_list="") -> list[str]:
    """The stored picks of a chosen audience: department labels, or person keys of the pasted addresses / full names.
    A name is never guessed: what matches nobody or several people is listed back and nothing is saved."""
    if kind not in AUDIENCES:
        raise Refused(tr("Оберіть, кого опитати."), 400)
    if kind == "all":
        return []
    if kind == "departments":
        picks = sorted(set(departments) & {d["label"] for d in department_counts(conn)})
        if not picks:
            raise Refused(tr("Оберіть хоча б один відділ."), 400)
        return picks
    if len(people_list) > people_rules.MAX_LIST_CHARS:
        raise Refused(tr("Список задовгий."), 400)
    found, unknown, ambiguous = people_rules.match_list(repo_people.directory(conn), people_list)
    if unknown or ambiguous:
        parts = []
        if unknown:
            parts.append(tr("не знайдено: {names}", names="; ".join(unknown[:MAX_SHOWN_UNMATCHED])))
        if ambiguous:
            parts.append(tr("кілька людей з таким імʼям, впишіть адресу: {names}", names="; ".join(
                f"{a['line']} ({', '.join(p['email'] for p in a['people'])})" for a in ambiguous[:MAX_SHOWN_UNMATCHED])))
        raise Refused(tr("Список не збережено, {problems}.", problems=". ".join(parts)), 400)
    rows = conn.execute("SELECT person_key FROM directory WHERE lower(work_email) = ANY(%s) AND person_key IS NOT NULL",
                        (found,)).fetchall()
    if not rows:
        raise Refused(tr("Впишіть людей, яких опитати."), 400)
    return sorted({r["person_key"] for r in rows})


def audience_labels(conn, cycle_id) -> list[str]:
    """The picks of a wave: department labels (kept), or person keys (only while it is a draft)."""
    return [r["value"] for r in conn.execute("SELECT value FROM pulse_audience_pick WHERE cycle_id = %s ORDER BY value",
                                             (cycle_id,)).fetchall()]


def draft_wave(conn, series_id, name, closes_on: date, dimension=SEG_DIM, open_question=False, audience="all",
               picks=(), actor=None) -> str:
    """P6: one open (draft or launched) wave per series. The cycle name is the wave name; a TEST name is what the test
    cycle rule needs in test mode."""
    name = (name or "").strip()
    if not 1 <= len(name) <= 200:
        raise Refused(tr("Вкажіть назву хвилі (до 200 символів)."), 400)
    if dimension not in DIMENSIONS:
        raise Refused(tr("Оберіть розбивку результатів зі списку."), 400)
    closes_at = datetime(closes_on.year, closes_on.month, closes_on.day, 23, 59, tzinfo=ZoneInfo("Europe/Kyiv"))
    with conn.transaction():
        s = conn.execute("SELECT template_code FROM pulse_series WHERE id = %s FOR UPDATE", (series_id,)).fetchone()
        if s is None:
            raise Refused(tr("Серії немає."), 404)
        if conn.execute("SELECT 1 FROM pulse_wave w JOIN cycle c ON c.id = w.cycle_id WHERE w.series_id = %s "
                        "AND c.status IN ('draft', 'launched')", (series_id,)).fetchone():
            raise Refused(tr("У серії вже є відкрита хвиля: закрийте її перед новою."))
        no = conn.execute("SELECT coalesce(max(wave_no), 0) + 1 AS n FROM pulse_wave WHERE series_id = %s",
                          (series_id,)).fetchone()["n"]
        cid = conn.execute("INSERT INTO cycle (name, kind, closes_at, created_by) VALUES (%s, 'pulse', %s, "
                           "(SELECT person_key FROM directory WHERE lower(work_email) = lower(%s))) RETURNING id",
                           (name, closes_at, actor)).fetchone()["id"]
        conn.execute("INSERT INTO pulse_wave (cycle_id, series_id, wave_no, closes_on, seg_dim, audience_kind) "
                     "VALUES (%s, %s, %s, %s, %s, %s)", (cid, series_id, no, closes_on, dimension, audience))
        for value in picks:
            conn.execute("INSERT INTO pulse_audience_pick (cycle_id, value) VALUES (%s, %s)", (cid, value))
        questions = CATALOGUE[s["template_code"]]["questions"] + (((OPEN_CODE, TEXT_SCALE),) if open_question else ())
        for pos, (code, scale) in enumerate(questions, 1):
            conn.execute("INSERT INTO pulse_wave_question (cycle_id, position, question_code, scale) VALUES (%s, %s, %s, %s)",
                         (cid, pos, code, scale))
    return cid


def _wave_row(conn, cycle_id, lock=""):
    return conn.execute("SELECT status, name FROM cycle WHERE id = %s AND kind = 'pulse'" + lock, (cycle_id,)).fetchone()


def launch_wave(conn, cycle_id, actor, holder_rows, master_key, bits, keys, signing_key=None, segments=False) -> None:
    """The signing key takes long to make, so it is made first, with no transaction and no lock held (a caller that
    wraps this in its own transaction passes `signing_key`, made before it). Then ONE transaction (the order the schema guard needs): audience = the directory people the wave asks, by person key, its count on
    the wave, then the single 'pulse' signing key, the answer key, the frozen holders and wrapped shares (as a 360 launch),
    then the draft -> launched flip. A wave whose audience could never reach k_total is refused before anything is written.
    `segments`: each person's label in the wave's dimension (department, location or length of service) is frozen with
    their audience row, and the headcount per label in the frame; a wave created with no dimension gets neither."""
    seen = _wave_row(conn, cycle_id)
    if seen is None or seen["status"] != "draft":
        raise Refused(tr("Хвиля вже не чернетка."))
    k = signing_key or role_keys.generate_role_key(master_key, bits)
    with conn.transaction():
        db_guard.take_transition_lock(conn)
        row = _wave_row(conn, cycle_id, " FOR UPDATE")
        if row is None or row["status"] != "draft":
            raise Refused(tr("Хвиля вже не чернетка."))
        if row != seen:  # renamed meanwhile: the name is what the screen's admission read
            raise Refused(tr("Хвиля змінилася під час запуску. Перевірте її і запустіть ще раз."))
        w = conn.execute("SELECT seg_dim, audience_kind FROM pulse_wave WHERE cycle_id = %s", (cycle_id,)).fetchone()
        dim, asked = w["seg_dim"], w["audience_kind"]
        segments = segments and dim != NONE_DIM
        label_sql, label_args = "NULL", ()
        if segments:
            label_sql, no_value = _LABEL_SQL[dim]
            label_args = (no_value,)
        n = conn.execute(
            "INSERT INTO pulse_audience (cycle_id, person_key, seg_label) SELECT %s, person_key, " + label_sql +
            " FROM directory WHERE person_key IS NOT NULL AND (%s = 'all' "
            "OR (%s = 'departments' AND " + _LABEL_SQL["department"][0] + " IN (SELECT value FROM pulse_audience_pick WHERE cycle_id = %s)) "
            "OR (%s = 'people' AND person_key IN (SELECT value FROM pulse_audience_pick WHERE cycle_id = %s)))",
            (cycle_id, *label_args, asked, asked, NO_DEPARTMENT, cycle_id, asked, cycle_id)).rowcount
        if n < K_TOTAL:
            raise Refused(tr("В аудиторії {n} людей: потрібно щонайменше {k}, інакше результат не буде показано.", n=n, k=K_TOTAL), 400)
        conn.execute("UPDATE pulse_wave SET audience_count = %s WHERE cycle_id = %s", (n, cycle_id))
        if asked == "people":  # the frozen audience is the one record from here on
            conn.execute("DELETE FROM pulse_audience_pick WHERE cycle_id = %s", (cycle_id,))
        if segments:  # before the flip: the frame is frozen with the wave
            conn.execute("INSERT INTO pulse_segment_frame (cycle_id, dim, label, headcount) "
                         "SELECT cycle_id, %s, seg_label, count(*) FROM pulse_audience WHERE cycle_id = %s "
                         "GROUP BY cycle_id, seg_label", (dim, cycle_id))
        conn.execute("INSERT INTO cycle_role_key (cycle_id, role, sign_public_key, sign_fingerprint, sign_private_key_enc) "
                     "VALUES (%s, 'pulse', %s, %s, %s)",
                     (cycle_id, k["sign_public_key"], k["sign_fingerprint"], k["sign_private_key_enc"]))
        conn.execute("INSERT INTO cycle_key (cycle_id, hpke_public_key, hpke_fingerprint) VALUES (%s, %s, %s)",
                     (cycle_id, keys.hpke_public_key, keys.hpke_fingerprint))
        _mark_launched(conn, cycle_id)
        for idx, h in enumerate(holder_rows, 1):
            conn.execute("INSERT INTO cycle_holder (cycle_id, idx, email, public_key, fingerprint) VALUES (%s, %s, %s, %s, %s)",
                         (cycle_id, idx, h["email"], h["public_key"], h["fingerprint"]))
        for idx, ciphertext in keys.wrapped:
            conn.execute("INSERT INTO wrapped_share (cycle_id, idx, ciphertext) VALUES (%s, %s, %s)", (cycle_id, idx, ciphertext))
        conn.execute("INSERT INTO published_counts (cycle_id) VALUES (%s) ON CONFLICT (cycle_id) DO NOTHING", (cycle_id,))
        audit(conn, cycle_id, "pulse_launch", actor, f"{len(holder_rows)} holders, audience {n}")


# --- two breakdowns over the same people (migration 0081)
OVERLAP_SQLSTATE = "SV302"
AUDIENCE_SQLSTATE = "SV303"


def _mark_launched(conn, cycle_id) -> None:
    """The draft -> launched flip. The database refuses it when another breakdown of the same people is open or recent."""
    try:
        conn.execute("UPDATE cycle SET status = 'launched', launched_at = now() WHERE id = %s", (cycle_id,))
    except psycopg.DatabaseError as e:
        if e.sqlstate not in (OVERLAP_SQLSTATE, AUDIENCE_SQLSTATE):
            raise
        say = overlap_message if e.sqlstate == OVERLAP_SQLSTATE else audience_message
        raise Refused(say(json.loads(e.diag.message_detail))) from None


def overlap_message(found: list[dict]) -> str:
    """`found`: the rows of pulse_breakdown_conflicts. Series and dimension names only."""
    waves = ", ".join(dict.fromkeys(tr("«{series}» (розбивка «{dim}»)", series=w["series"], dim=tr(DIMENSIONS[w["dim"]])) for w in found))
    dims = {w["dim"] for w in found}
    same = tr("з такою самою розбивкою («{dim}») або ", dim=tr(DIMENSIONS[dims.pop()])) if len(dims) == 1 else ""
    day = max(date.fromisoformat(str(w["free_on"])) for w in found)
    closed = tr(" (ті хвилі також мають бути закриті)") if any(w["is_open"] for w in found) else ""
    return tr("Ці самі люди вже є в хвилі з іншою розбивкою: {waves}. Два різні розрізи тих самих людей можна відняти один від одного й дізнатися відповіді малої групи. Видаліть цю чернетку й створіть нову {same}без розбивки, або зачекайте до {day}{closed}.",
              waves=waves, same=same, day=f"{day:%d.%m.%Y}", closed=closed)


def audience_message(found: list[dict]) -> str:
    """`found`: the rows of pulse_audience_conflicts. Series names only."""
    waves = ", ".join(dict.fromkeys(tr("«{series}»", series=w["series"]) for w in found))
    day = max(date.fromisoformat(str(w["free_on"])) for w in found)
    return tr("Склад людей майже такий самий, як у хвилі {waves}: різниця менша за {k} людей. Віднявши один результат від іншого, можна дізнатися їхні відповіді. Оберіть тих самих людей або змініть склад щонайменше на {k}, чи зачекайте до {day}.",
              waves=waves, k=K_SEG, day=f"{day:%d.%m.%Y}")


def overlap_warning(conn, cycle_id) -> str | None:
    """For the page of a draft: the refusal a launch would get now, or None. Advisory; the launch checks again."""
    found = conn.execute("SELECT * FROM pulse_breakdown_conflicts(%s)", (cycle_id,)).fetchall()
    return overlap_message(found) if found else None


# --- respondent side: roster membership, the one issuance row and the blind signature (P13, P21)
def my_waves(conn, email):
    """Launched waves whose frozen audience holds this person: name, close date, whether a ballot was taken (P21) and whether
    the system holds the keys (`test_keys`: no anonymity, the page must say so)."""
    return conn.execute(
        """SELECT w.cycle_id, c.name, w.closes_on, w.seg_dim, c.test_keys, (i.cycle_id IS NOT NULL) AS issued
             FROM pulse_audience a JOIN directory d ON d.person_key = a.person_key
             JOIN pulse_wave w ON w.cycle_id = a.cycle_id JOIN cycle c ON c.id = w.cycle_id
             LEFT JOIN pulse_issuance i ON i.cycle_id = a.cycle_id AND i.person_key = a.person_key
            WHERE lower(d.work_email) = lower(%s) AND c.status = 'launched' AND c.kind = 'pulse'
            ORDER BY w.closes_on, c.name""", (email,)).fetchall()


def my_seg_label(conn, cycle_id, email) -> str | None:
    """The person's OWN frozen label in a wave (None: the wave has no segments)."""
    row = conn.execute(
        "SELECT a.seg_label FROM pulse_audience a JOIN directory d ON d.person_key = a.person_key "
        "WHERE a.cycle_id = %s AND lower(d.work_email) = lower(%s)", (cycle_id, email)).fetchone()
    return row["seg_label"] if row else None


def claim_issuance(conn, cycle_id, pkey, blinded_hash) -> bool:
    """P21: the one issuance row of a person in the frozen audience of a launched wave. True = claimed now; False = there
    is a row already, or no right to one. A concurrent claim of the same person is waited for, not failed."""
    return conn.execute(
        """INSERT INTO pulse_issuance (cycle_id, person_key, blinded_hash)
           SELECT a.cycle_id, a.person_key, %s FROM pulse_audience a JOIN cycle c ON c.id = a.cycle_id
            WHERE a.cycle_id = %s AND a.person_key = %s AND c.status = 'launched' AND c.kind = 'pulse'
           ON CONFLICT (cycle_id, person_key) DO NOTHING""",
        (blinded_hash, cycle_id, pkey)).rowcount == 1


def wave_keys(conn, cycle_id, email):
    """F1 for a pulse wave: the one `pulse` signing key and the answer key with their fingerprints, only while the wave is
    launched and only for a person in its frozen audience; else None."""
    return conn.execute(
        """SELECT k.sign_public_key, k.sign_fingerprint, h.hpke_public_key, h.hpke_fingerprint
             FROM cycle_role_key k JOIN cycle c ON c.id = k.cycle_id AND c.kind = 'pulse' AND c.status = 'launched'
             JOIN cycle_key h ON h.cycle_id = k.cycle_id
            WHERE k.cycle_id = %s AND k.role = %s
              AND EXISTS (SELECT 1 FROM pulse_audience a JOIN directory d ON d.person_key = a.person_key
                           WHERE a.cycle_id = k.cycle_id AND lower(d.work_email) = lower(%s))""",
        (cycle_id, PULSE_ROLE, email)).fetchone()


def wave_code(row) -> str:
    """The F2 code of a `wave_keys` row (test and dev links carry it in the fragment, like 360)."""
    return pulse_keyset_code(bytes(row["sign_public_key"]), bytes(row["hpke_public_key"]))


def launched_code(conn, cycle_id) -> str | None:
    """The F2 code of a launched wave for its admin page (to put into the launch announcement), else None."""
    row = conn.execute(
        """SELECT k.sign_public_key, h.hpke_public_key FROM cycle_role_key k
             JOIN cycle c ON c.id = k.cycle_id AND c.kind = 'pulse' AND c.status = 'launched'
             JOIN cycle_key h ON h.cycle_id = k.cycle_id WHERE k.cycle_id = %s AND k.role = %s""",
        (cycle_id, PULSE_ROLE)).fetchone()
    return wave_code(row) if row else None


def issue_ballot(conn, master_key, cycle_id, email, blinded_b64) -> str:
    """B2/B7/P21: one blind signature per person and wave. The issuance row and the signature are ONE transaction (a
    malformed message leaves no row). The signature is made under the key derived for cycle | `pulse` | `pulse`, so it is
    good for this wave only. The row keeps the SHA-256 of the blinded message (0058) while the wave is launched: the same
    message gets the same signature again (RSA signing is deterministic), so a lost response can be retried; any other
    message is refused, and so is a row without a hash. Returns the base64 blind signature; never logs the blinded value."""
    if len(blinded_b64) > issuance.MAX_BODY_CHARS:
        raise issuance.BadMessage()
    try:
        blinded = base64.b64decode(blinded_b64, validate=True)
    except (binascii.Error, ValueError):
        raise issuance.BadMessage() from None
    digest = hashlib.sha256(blinded).digest()
    with conn.transaction():
        # The share lock makes a concurrent close wait, so its clearing of the hashes sees this row too (0058).
        launched = conn.execute("SELECT 1 FROM cycle WHERE id = %s AND kind = 'pulse' AND status = 'launched' FOR SHARE",
                                (cycle_id,)).fetchone()
        key = conn.execute("SELECT sign_private_key_enc FROM cycle_role_key WHERE cycle_id = %s AND role = %s",
                           (cycle_id, PULSE_ROLE)).fetchone()
        pkey = person_key(conn, email)
        if launched is None or key is None or key["sign_private_key_enc"] is None or pkey is None:
            raise issuance.NotAllowed()
        if not claim_issuance(conn, cycle_id, pkey, digest):
            row = conn.execute("SELECT blinded_hash FROM pulse_issuance WHERE cycle_id = %s AND person_key = %s",
                               (cycle_id, pkey)).fetchone()
            if row is None:
                raise issuance.NotAllowed()
            if row["blinded_hash"] is None or not hmac.compare_digest(bytes(row["blinded_hash"]), digest):
                raise issuance.AlreadyIssued()
        try:
            sig = role_keys.sign_blinded(key["sign_private_key_enc"], master_key, blinded,
                                         ballot_info(str(cycle_id), PULSE_TARGET, PULSE_ROLE))
        except BallotError:
            raise issuance.BadMessage() from None
    return base64.b64encode(sig).decode("ascii")


# --- results
def wave_result(conn, cycle_id) -> WaveResult | None:
    row = conn.execute("SELECT payload FROM pulse_result WHERE cycle_id = %s AND dim = 'total' AND label = 'total' AND shown",
                       (cycle_id,)).fetchone()
    return wave_result_from_payload(row["payload"]) if row else None


def segment_results(conn, cycle_id) -> list[tuple[str, dict[str, tuple[int, float]]]]:
    """(label, {question code -> (n, score)}) of every row of the wave's one dimension; a question that is not in the
    dict is hidden. The one source of the results page and the CSV. Empty: the wave has no breakdown. Bands of length of
    service come in their own order, everything else by label."""
    rows = conn.execute("SELECT label, payload FROM pulse_result WHERE cycle_id = %s AND dim = ANY(%s) ORDER BY label",
                        (cycle_id, list(SEG_DIMS))).fetchall()
    order = {name: i for i, (_, name) in enumerate(TENURE_BANDS)}
    return [(r["label"], {q["code"]: (q["n"], q["score"]) for q in (r["payload"] or {}).get("questions", ())})
            for r in sorted(rows, key=lambda r: (order.get(r["label"], len(order)), r["label"]))]


def open_answers(conn, cycle_id) -> list[str]:
    """The shuffled answers to the open question; empty when the wave has none to show."""
    row = conn.execute("SELECT payload FROM pulse_result WHERE cycle_id = %s AND dim = 'open' AND shown",
                       (cycle_id,)).fetchone()
    return list(row["payload"]["texts"]) if row else []


def series_results(conn, series_id) -> list[tuple[int, WaveResult | None]]:
    """(wave_no, total result or None) of every wave: the input of core `trend_total` (P2)."""
    return [(w["wave_no"], wave_result(conn, w["cycle_id"])) for w in list_waves(conn, series_id)]
