"""Surveys email notifications, the pure part. No I/O, no clock reads: callers pass `now`.

Events are cycle-level and go to every approved participant (launched, deadline near, closed, manual reminder) or to
the reviewee (report released). Nothing here knows who has answered: the notifier never reads `participant.done`
(X2), so a mail can never reveal participation. Texts carry no names, counts or answers, only the cycle name and the
app home link (X4)."""
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

KYIV = ZoneInfo("Europe/Kyiv")
SLOT_HOUR = 10  # X5: reminders go out at 10:00 Europe/Kyiv on workdays
MAX_ATTEMPTS = 5  # X6: one-shot events retry up to 5 times

LAUNCHED, DEADLINE_NEAR, CLOSED, REPORT_RELEASED, REMINDER_MANUAL = (
    "launched", "deadline_near", "closed", "report_released", "reminder_manual")
REPORT_SHARED = "report_shared"  # to the reviewee when their manager shares the report (0072)
KINDS = (LAUNCHED, DEADLINE_NEAR, CLOSED, REPORT_RELEASED, REMINDER_MANUAL, REPORT_SHARED)
REMINDER_KINDS = (DEADLINE_NEAR, REMINDER_MANUAL)  # sent at the slot, never retried past it, deleted at close
ONE_SHOT_SLOT = "once"
GUEST_INVITE, GUEST_CODE = "guest_invite", "guest_code"  # outside reviewers (0069): queued by the web app
GUEST_KINDS = (GUEST_INVITE, GUEST_CODE)
GUEST_CODE_LIFETIME = timedelta(minutes=10)
DEADLINE_DAYS = (2, 1)  # T-2 and T-1


def is_workday(d: date) -> bool:
    return d.weekday() < 5


def _prev_workday(d: date) -> date:
    while not is_workday(d):
        d -= timedelta(days=1)
    return d


def slot_label(d: date) -> str:
    return d.isoformat()


def reminder_slots(closes_at: datetime) -> list[str]:
    """X5: the slots of the deadline-near event: T-2 and T-1 days before the Kyiv deadline date, a weekend date
    moved back to the Friday; two days that land on the same date make ONE slot."""
    closes = closes_at.astimezone(KYIV).date()
    return sorted({slot_label(_prev_workday(closes - timedelta(days=n))) for n in DEADLINE_DAYS})


def slot_is_due(slot: str, now: datetime) -> bool:
    """True from 10:00 Kyiv of the slot date until the end of that Kyiv day (a reminder is not sent after its day)."""
    local = now.astimezone(KYIV)
    return slot_label(local.date()) == slot and local.time() >= time(SLOT_HOUR)


def slot_expired(slot: str, now: datetime) -> bool:
    return slot < slot_label(now.astimezone(KYIV).date())


def next_slot(now: datetime) -> str:
    """X7: the next workday whose 10:00 Kyiv is still ahead of `now` (today before 10:00, else the next workday)."""
    local = now.astimezone(KYIV)
    d = local.date()
    if not (is_workday(d) and local.time() < time(SLOT_HOUR)):
        d += timedelta(days=1)
    while not is_workday(d):
        d += timedelta(days=1)
    return slot_label(d)


def today_kyiv(now: datetime) -> date:
    return now.astimezone(KYIV).date()


def clean_recipients(emails) -> list[str]:
    """Lower-cased, de-duplicated, sorted; anything that is not one plain address is dropped."""
    out = set()
    for e in emails:
        e = (e or "").strip().lower()
        if e.count("@") == 1 and " " not in e and "." in e.partition("@")[2] and e[0] != "@":
            out.add(e)
    return sorted(out)


def parse_allowlist(raw: str | None) -> frozenset[str]:
    return frozenset(clean_recipients((raw or "").replace(";", ",").split(",")))


def retry_status(kind: str, attempts_after: int, slot: str, now: datetime) -> str:
    """The status of a row whose send FAILED (`attempts_after` includes this try): back to 'pending' while retries are
    left (a reminder only within its own slot day), else 'failed'."""
    if attempts_after >= MAX_ATTEMPTS or (kind in REMINDER_KINDS and slot_expired(slot, now)):
        return "failed"
    return "pending"


_TEXTS = {
    LAUNCHED: ("Опитування «{cycle}» розпочато",
               "Розпочато опитування «{cycle}». Відкрийте портал опитувань, щоб побачити свої форми:\n{link}"),
    DEADLINE_NEAR: ("Нагадування: опитування «{cycle}» скоро завершується",
                    "Опитування «{cycle}» скоро завершується. Якщо ви ще не заповнили форми, зробіть це на порталі "
                    "(якщо вже заповнили, просто проігноруйте цей лист):\n{link}"),
    REMINDER_MANUAL: ("Нагадування: опитування «{cycle}»",
                      "Нагадування про опитування «{cycle}». Якщо ви ще не заповнили форми, зробіть це на порталі "
                      "(якщо вже заповнили, просто проігноруйте цей лист):\n{link}"),
    CLOSED: ("Опитування «{cycle}» завершено",
             "Опитування «{cycle}» завершено, нові відповіді більше не приймаються. Дякуємо за участь:\n{link}"),
    REPORT_RELEASED: ("Ваш звіт за опитуванням «{cycle}» доступний",
                      "Ваш звіт за опитуванням «{cycle}» доступний на порталі опитувань:\n{link}"),
    REPORT_SHARED: ("Вашим звітом за опитуванням «{cycle}» поділилися",
                    "Ваш керівник відкрив іншій людині доступ до оцінок з вашого звіту за опитуванням «{cycle}». Хто має "
                    "доступ і з якої дати, видно на сторінці звіту, там же доступ можна забрати:\n{link}"),
}


# A real cycle's launch mail: where the holders posted the cycle code. Never the code itself: the server that sends this
# mail is the one the code is there to check.
_CODE_AT = ("\n\nПерш ніж відповідати, відкрийте посилання з кодом циклу, яке опублікували тримачі ключів {where}. "
            "Код підтверджує, що ключі шифрування не підмінено. У цьому листі коду немає навмисно.")
_ANYWHERE = "в повідомленні для всіх працівників"


def render(kind: str, cycle_name: str, link: str, real_run: bool = False, announce_place: str = "") -> tuple[str, str]:
    """(subject, plain text) in Ukrainian. Only the cycle name, the link and, in a real cycle's launch mail, the place of the
    code; whitespace in the name and the place is collapsed, so neither can add a line break."""
    subject, body = _TEXTS[kind]
    name, place = (" ".join((s or "").split()) for s in (cycle_name, announce_place))
    text = body.format(cycle=name, link=link)
    if kind == LAUNCHED and real_run:
        text += _CODE_AT.format(where=f"тут: {place}" if place else _ANYWHERE)
    return subject.format(cycle=name), text


_GUEST_TEXTS = {
    GUEST_INVITE: ("Запрошення відповісти на опитування «{cycle}»",
                   "Вас запрошено відповісти на опитування «{cycle}». Відкрийте посилання й отримайте одноразовий код для "
                   "входу:\n{link}\n\nЯкщо ви не очікували цього листа, нічого не робіть."),
    GUEST_CODE: ("Код входу до опитування «{cycle}»",
                 "Ваш одноразовий код: {secret}\nВін діє 10 хвилин. Якщо ви його не замовляли, нічого не робіть."),
}


def render_guest(kind: str, cycle_name: str, link: str, secret: str | None = None) -> tuple[str, str]:
    """(subject, text) of an outside reviewer's mail. The invitation carries the link; the code mail carries only the code."""
    subject, body = _GUEST_TEXTS[kind]
    name = " ".join((cycle_name or "").split())
    return subject.format(cycle=name), body.format(cycle=name, link=link, secret=secret)
