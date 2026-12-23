"""Surveys email notifications, the pure part. No I/O, no clock reads: callers pass `now`.

Events are cycle-level and go to every approved participant (launched, closed) or to the reviewee (report released).
The two reminders (deadline near, manual) go only to people who still have an open form, and say how many of their OWN
forms are left (0087), the deadline and a link to the reader's own list of forms; nothing about anyone else is in a
mail or in the audit. Other texts carry no names, counts or answers, only the cycle name and the app home link (X4)."""
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

KYIV = ZoneInfo("Europe/Kyiv")
SLOT_HOUR = 10  # X5: reminders go out at 10:00 Europe/Kyiv on workdays
MAX_ATTEMPTS = 5  # X6: one-shot events retry up to 5 times

LAUNCHED, DEADLINE_NEAR, CLOSED, REPORT_RELEASED, REMINDER_MANUAL = (
    "launched", "deadline_near", "closed", "report_released", "reminder_manual")
REPORT_SHARED = "report_shared"  # to the reviewee when their manager shares the report (0072)
REOPENED = "reopened"  # to the one person whose form HR opened again (0098)
UNLOCK_WINDOW = "unlock_window"  # to the key holders and the admin who opened the window (0102, real cycles)
KINDS = (LAUNCHED, DEADLINE_NEAR, CLOSED, REPORT_RELEASED, REMINDER_MANUAL, REPORT_SHARED, REOPENED, UNLOCK_WINDOW)
REMINDER_KINDS = (DEADLINE_NEAR, REMINDER_MANUAL)  # sent at the slot, never retried past it, deleted at close
# neither audited nor logged, so no count of them is readable: who has not answered, whose form was opened again
UNCOUNTED_KINDS = REMINDER_KINDS + (REOPENED,)
ONE_SHOT_SLOT = "once"
GUEST_INVITE, GUEST_CODE = "guest_invite", "guest_code"  # outside reviewers (0069): queued by the web app
GUEST_KINDS = (GUEST_INVITE, GUEST_CODE)
GUEST_CODE_LIFETIME = timedelta(minutes=10)
DEADLINE_DAYS = (2, 1)  # T-2 and T-1: the default of a cycle's schedule (`cycle.reminder_days`, 0092)
MAX_REMINDER_DAYS, MAX_REMINDERS = 30, 6  # the database check of 0092 repeats both


def parse_reminder_days(raw: str) -> tuple[int, ...] | None:
    """«3, 1, 0» -> (3, 1, 0): days before the deadline, 0 = the day itself. Empty = the default; None = not valid."""
    parts = (raw or "").replace(",", " ").replace(";", " ").split()
    if not parts:
        return DEADLINE_DAYS
    if not all(p.isascii() and p.isdigit() and len(p) <= 2 for p in parts):
        return None
    days = tuple(sorted({int(p) for p in parts}, reverse=True))
    return days if len(days) <= MAX_REMINDERS and days[0] <= MAX_REMINDER_DAYS else None


def reminder_days_text(days) -> str:
    return ", ".join(str(d) for d in (days or DEADLINE_DAYS))


def is_workday(d: date) -> bool:
    return d.weekday() < 5


def _prev_workday(d: date) -> date:
    while not is_workday(d):
        d -= timedelta(days=1)
    return d


def slot_label(d: date) -> str:
    return d.isoformat()


def reminder_slots(closes_at: datetime, days=DEADLINE_DAYS) -> list[str]:
    """X5: the slots of the deadline-near event: each of `days` before the Kyiv deadline date (0 = that date), a
    weekend date moved back to the Friday; two days that land on the same date make ONE slot."""
    closes = closes_at.astimezone(KYIV).date()
    return sorted({slot_label(_prev_workday(closes - timedelta(days=n))) for n in days})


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
    DEADLINE_NEAR: ("Нагадування: опитування «{cycle}» триває",
                    "Нагадування про опитування «{cycle}». Якщо ви ще не заповнили форми, зробіть це на порталі "
                    "(якщо вже заповнили, просто проігноруйте це повідомлення):\n{link}"),
    REMINDER_MANUAL: ("Нагадування: опитування «{cycle}»",
                      "Нагадування про опитування «{cycle}». Якщо ви ще не заповнили форми, зробіть це на порталі "
                      "(якщо вже заповнили, просто проігноруйте це повідомлення):\n{link}"),
    CLOSED: ("Опитування «{cycle}» завершено",
             "Опитування «{cycle}» завершено, нові відповіді більше не приймаються. Дякуємо за участь:\n{link}"),
    REPORT_RELEASED: ("Ваш звіт за опитуванням «{cycle}» доступний",
                      "Ваш звіт за опитуванням «{cycle}» доступний на порталі опитувань:\n{link}"),
    REPORT_SHARED: ("Вашим звітом за опитуванням «{cycle}» поділилися",
                    "Ваш керівник відкрив іншій людині доступ до оцінок з вашого звіту за опитуванням «{cycle}». Хто має "
                    "доступ і з якої дати, видно на сторінці звіту, там же доступ можна забрати:\n{link}"),
    REOPENED: ("Форму опитування «{cycle}» відкрито повторно",
               "Вам повторно відкрили одну з ваших форм в опитуванні «{cycle}». Заповніть і надішліть її ще раз до "
               "завершення опитування:\n{link}"),
    UNLOCK_WINDOW: ("Відкрито вікно результатів опитування «{cycle}»",
                    "Відкрито вікно відкриття результатів опитування «{cycle}» на 48 годин. Тримачам ключа: підтвердьте "
                    "свою частину на порталі, сторінка «Відкриття результатів». Якщо ви цього вікна не очікували, "
                    "нічого не надсилайте й повідомте адміністратора опитувань:\n{link}"),
}


# A real cycle's launch mail: where the holders posted the cycle code. Never the code itself: the server that sends this
# mail is the one the code is there to check.
_CODE_AT = ("\n\nПерш ніж відповідати, відкрийте посилання з кодом циклу, яке опублікували тримачі ключів {where}. "
            "Код підтверджує, що ключі шифрування не підмінено. У цьому листі коду немає навмисно.")
_ANYWHERE = "в повідомленні для всіх працівників"

_TEXTS_EN = {
    LAUNCHED: ("The survey “{cycle}” has started",
               "The survey “{cycle}” has started. Open the survey portal to see your forms:\n{link}"),
    DEADLINE_NEAR: ("Reminder: the survey “{cycle}” is still open",
                    "A reminder about the survey “{cycle}”. If you have not filled in your forms yet, do it on the portal "
                    "(if you have already filled them in, just ignore this message):\n{link}"),
    REMINDER_MANUAL: ("Reminder: the survey “{cycle}”",
                      "A reminder about the survey “{cycle}”. If you have not filled in your forms yet, do it on the portal "
                      "(if you have already filled them in, just ignore this message):\n{link}"),
    CLOSED: ("The survey “{cycle}” has ended",
             "The survey “{cycle}” has ended, new answers are no longer accepted. Thank you for taking part:\n{link}"),
    REPORT_RELEASED: ("Your report for the survey “{cycle}” is available",
                      "Your report for the survey “{cycle}” is available on the survey portal:\n{link}"),
    REPORT_SHARED: ("Your report for the survey “{cycle}” has been shared",
                    "Your manager has given another person access to the scores from your report for the survey “{cycle}”. "
                    "Who has access and from which date is shown on the report page, and you can take the access away "
                    "there:\n{link}"),
    REOPENED: ("A form of the survey “{cycle}” has been opened again",
               "One of your forms in the survey “{cycle}” has been opened for you again. Fill it in and send it once more "
               "before the survey ends:\n{link}"),
    UNLOCK_WINDOW: ("The results window of the survey “{cycle}” is open",
                    "A 48-hour window to open the results of the survey “{cycle}” is open. Key holders: confirm your part "
                    "on the portal, page “Opening results”. If you did not expect this window, send nothing and tell the "
                    "surveys administrator:\n{link}"),
}
_CODE_AT_EN = ("\n\nBefore you answer, open the link with the cycle code that the key holders posted {where}. "
               "The code confirms that the encryption keys have not been replaced. This mail deliberately does not contain "
               "the code.")
_ANYWHERE_EN = "in a message to all employees"


# The launch mail of a cycle where somebody has a second manager (0104).
_TWO_MANAGERS = ("\n\nУ цьому опитуванні в частини людей двоє керівників: керівник і другий керівник. Оцінки керівників "
                 "підписані: отримувачі звіту бачать, хто з них яку оцінку поставив. Хто відкриє звіт про людину, "
                 "сказано у формі перед відповіддю.")
_TWO_MANAGERS_EN = ("\n\nIn this survey some people have two managers: a manager and a second manager. Managers' scores are "
                    "signed: those who receive the report see which of them gave which score. The form says, before you "
                    "answer, who will open the report about a person.")


def render(kind: str, cycle_name: str, link: str, real_run: bool = False, announce_place: str = "",
           lang: str = "uk", open_forms: int | None = None, deadline: datetime | None = None,
           two_managers: bool = False) -> tuple[str, str]:
    """(subject, plain text) in `lang` ('en', anything else is Ukrainian). Only the cycle name, the link, in a reminder
    the deadline and the reader's own count of open forms, and in a real cycle's launch mail the place of the code;
    whitespace in the name and the place is collapsed, so neither can add a line break."""
    en = lang == "en"
    subject, body = (_TEXTS_EN if en else _TEXTS)[kind]
    name, place = (" ".join((s or "").split()) for s in (cycle_name, announce_place))
    text = body.format(cycle=name, link=link)
    if kind in REMINDER_KINDS and deadline:
        when = deadline.astimezone(KYIV).strftime("%d.%m.%Y %H:%M")
        text += f"\n\nDeadline: {when} (Kyiv time)." if en else f"\n\nДедлайн: {when} (за Києвом)."
    if kind in REMINDER_KINDS and open_forms:  # the reader's own forms only
        text += (f"\n\nYour forms still to fill in: {open_forms}." if en
                 else f"\n\nНезаповнених форм у вас залишилося: {open_forms}.")
    if kind == LAUNCHED and two_managers:
        text += _TWO_MANAGERS_EN if en else _TWO_MANAGERS
    if kind == LAUNCHED and real_run:
        where = (f"here: {place}" if en else f"тут: {place}") if place else (_ANYWHERE_EN if en else _ANYWHERE)
        text += (_CODE_AT_EN if en else _CODE_AT).format(where=where)
    return subject.format(cycle=name), text


_GUEST_TEXTS = {
    GUEST_INVITE: ("Запрошення відповісти на опитування «{cycle}»",
                   "Вас запрошено відповісти на опитування «{cycle}». Відкрийте посилання й отримайте одноразовий код для "
                   "входу:\n{link}\n\nЯкщо ви не очікували цього листа, нічого не робіть."),
    GUEST_CODE: ("Код входу до опитування «{cycle}»",
                 "Ваш одноразовий код: {secret}\nВін діє 10 хвилин. Якщо ви його не замовляли, нічого не робіть."),
}


_GUEST_TEXTS_EN = {
    GUEST_INVITE: ("Invitation to answer the survey “{cycle}”",
                   "You are invited to answer the survey “{cycle}”. Open the link and get a one-time code to sign "
                   "in:\n{link}\n\nIf you did not expect this mail, do nothing."),
    GUEST_CODE: ("Sign-in code for the survey “{cycle}”",
                 "Your one-time code: {secret}\nIt is valid for 10 minutes. If you did not ask for it, do nothing."),
}
# The code stands once in the two-language mail, under a label in both languages, above both texts.
_GUEST_CODE_BOTH = ("Ваш одноразовий код / Your one-time code: {secret}\n\n"
                    "Він діє 10 хвилин. Якщо ви його не замовляли, нічого не робіть.\n\n----------\n\n"
                    "It is valid for 10 minutes. If you did not ask for it, do nothing.")


def render_guest(kind: str, cycle_name: str, link: str, secret: str | None = None) -> tuple[str, str]:
    """(subject, text) of an outside reviewer's mail. The invitation carries the link; the code mail carries only the code.
    A guest has no account and so no saved language: one mail with Ukrainian, then English."""
    name = " ".join((cycle_name or "").split())
    pairs = (_GUEST_TEXTS[kind], _GUEST_TEXTS_EN[kind])
    bodies = ((_GUEST_CODE_BOTH,) if kind == GUEST_CODE else [b for _, b in pairs])
    return (" / ".join(s.format(cycle=name) for s, _ in pairs),
            "\n\n----------\n\n".join(b.format(cycle=name, link=link, secret=secret) for b in bodies))
