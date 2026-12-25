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
ONE_TO_ONE, ONE_TO_ONE_LATE = "one_to_one", "one_to_one_late"  # to a manager: hold the 1-2-1; its term has passed (0121)
MANAGER_KINDS = (ONE_TO_ONE, ONE_TO_ONE_LATE)
ACCESS_APPROVAL = "access_approval"  # at the launch, to the person who approved who sees the reports (0191)
LISTS_WAIT = "lists_wait"  # once after the launch, to whoever approves lists of peers that wait (0185)
REMINDER_ADMIN = "reminder_admin"  # to the cycle admins on the scheduled reminder days (0140)
# 0204: about who will be asked, never about answers
CHOOSE_PEERS, APPROVE_LIST = "choose_peers", "approve_list"
LOW_PARTICIPATION = "low_participation"  # to every manager with people in a cycle, on a counting day (0203)
REPORT_RECEIVED = "report_received"  # to a named recipient of an opened report who is not the manager (0205)
KINDS = (LAUNCHED, DEADLINE_NEAR, CLOSED, REPORT_RELEASED, REMINDER_MANUAL, REPORT_SHARED, REOPENED, UNLOCK_WINDOW,
         REMINDER_ADMIN, LISTS_WAIT, CHOOSE_PEERS, APPROVE_LIST, LOW_PARTICIPATION, REPORT_RECEIVED, *MANAGER_KINDS,
         ACCESS_APPROVAL)
REMINDER_KINDS = (DEADLINE_NEAR, REMINDER_MANUAL)  # sent at the slot, never retried past it, deleted at close
# one letter per person and day holds all of these (0140); each is of its own day and is deleted at close
LETTER_KINDS = REMINDER_KINDS + (REMINDER_ADMIN, LOW_PARTICIPATION)
# neither audited nor logged, so no count is readable: who has not answered, whose form was opened again, how many lists wait
UNCOUNTED_KINDS = LETTER_KINDS + (REOPENED, LISTS_WAIT, CHOOSE_PEERS, APPROVE_LIST)
ONE_SHOT_SLOT = "once"
GUEST_INVITE, GUEST_CODE = "guest_invite", "guest_code"  # outside reviewers (0069): queued by the web app
GUEST_KINDS = (GUEST_INVITE, GUEST_CODE)
GUEST_CODE_LIFETIME = timedelta(minutes=10)
DEADLINE_DAYS = (2, 1)  # T-2 and T-1: what a cycle without a plan of its own has (the column default of 0092)
# What a new 360 draft starts with (0140): the middle, 3 days before, the deadline day, the working day after it.
NEW_DAYS = (3, 0)
NEW_PLAN = {"reminder_middle": True, "reminder_after": True, "reminder_admins": True}
MAX_REMINDER_DAYS, MAX_REMINDERS = 30, 6  # the database check of 0092 repeats both


def parse_reminder_days(raw: str) -> tuple[int, ...] | None:
    """«3, 1, 0» -> (3, 1, 0): days before the deadline, 0 = the day itself. Empty = the default of a new
    cycle; None = not valid."""
    parts = (raw or "").replace(",", " ").replace(";", " ").split()
    if not parts:
        return NEW_DAYS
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


def _next_workday(d: date) -> date:
    while not is_workday(d):
        d += timedelta(days=1)
    return d


def slot_label(d: date) -> str:
    return d.isoformat()


def reminder_slots(closes_at: datetime, days=DEADLINE_DAYS, start: datetime | None = None) -> list[str]:
    """X5: the slots of the deadline-near event: each of `days` before the Kyiv deadline date (0 = that date), a
    weekend date moved back to the Friday; two days that land on the same date make ONE slot. With `start`, only days after
    the day of the start: the "started" mail goes on that one."""
    closes = closes_at.astimezone(KYIV).date()
    slots = {slot_label(_prev_workday(closes - timedelta(days=n))) for n in days}
    return sorted(s for s in slots if start is None or s > slot_label(start.astimezone(KYIV).date()))


def middle_slot(start: datetime, closes_at: datetime) -> str | None:
    """The day halfway between the start and the deadline, a weekend moved back to the Friday. None = no such day after
    the day of the start."""
    first, last = (x.astimezone(KYIV).date() for x in (start, closes_at))
    day = _prev_workday(first + (last - first) // 2)
    return slot_label(day) if day > first else None


def after_slot(closes_at: datetime) -> str:
    """The first working day after the deadline."""
    return slot_label(_next_workday(closes_at.astimezone(KYIV).date() + timedelta(days=1)))


def after_extension_slot(old_deadline: datetime, extended_at: datetime | None) -> str | None:
    """The reminder of «the next day» in a cycle with the new rules, where nothing is accepted after a deadline.
    Extension made before the day of the old deadline: None; the plan has moved with the deadline and its own days remind.
    Made on that day or after it (people have found the form closed): the first working day after the extension, which for
    one made on the day itself is the day after the old deadline. Never extended (None): nothing."""
    if extended_at is None or today_kyiv(extended_at) < today_kyiv(old_deadline):
        return None
    return after_slot(max(old_deadline, extended_at))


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
    if attempts_after >= MAX_ATTEMPTS or (kind in LETTER_KINDS and slot_expired(slot, now)):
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
    LISTS_WAIT: ("Опитування «{cycle}»: списки колег чекають на вас",
                 "Опитування «{cycle}» розпочато, але списки колег, на які ви маєте погодитися, ще чекають. Колеги з такого "
                 "списку не отримають форм, доки його не погоджено, а після дедлайну погодити його вже не можна. Перегляньте "
                 "списки й погодьте їх:\n{link}"),
    CHOOSE_PEERS: ("Опитування «{cycle}»: оберіть колег",
                   "В опитуванні «{cycle}» потрібно обрати колег, які дадуть вам відгук. Відкрийте сторінку вибору, складіть "
                   "або підтвердіть свій список:\n{link}"),
    APPROVE_LIST: ("Опитування «{cycle}»: погодьте список колег",
                   "В опитуванні «{cycle}» є список колег, який чекає на ваше погодження. Колеги з такого списку не отримають "
                   "форм, доки його не погоджено:\n{link}"),
    LOW_PARTICIPATION: ("Опитування «{cycle}»: заповнено мало форм",
                        "В опитуванні «{cycle}» поки що заповнено мало форм. Будь ласка, нагадайте своїй команді про "
                        "опитування:\n{link}"),
    REPORT_RECEIVED: ("Вам доступний звіт за опитуванням «{cycle}»",
                      "Вам доступний звіт за опитуванням «{cycle}» на порталі опитувань:\n{link}"),
    ACCESS_APPROVAL: ("Опитування «{cycle}» запущено: хто бачить звіти",
                      "Опитування «{cycle}» запущено, і в ньому записано, що ви затвердили, хто бачить звіти. Перевірте "
                      "список нижче. Якщо ви цього не затверджували або щось не так, повідомте HR і власника компанії."
                      "\n{link}"),
    ONE_TO_ONE: ("Оцінку «{cycle}» завершено: проведіть 1-2-1",
                 "Збір відповідей в опитуванні «{cycle}» завершено, і HR перевірив звіти ваших підлеглих. Прочитайте їх і "
                 "проведіть з кожною людиною 1-2-1 за результатами протягом 10 робочих днів. Після зустрічі додайте "
                 "посилання на самарі: його чекає HR. Людина підтвердить зустріч на порталі, коли HR відкриє їй звіт. "
                 "Список людей і поле для посилання:\n{link}"),
    ONE_TO_ONE_LATE: ("Нагадування: 1-2-1 за опитуванням «{cycle}»",
                      "Строк 1-2-1 за результатами опитування «{cycle}» (10 робочих днів) минув, а посилання на самарі є "
                      "не для всіх ваших підлеглих. Проведіть зустрічі, які лишилися, і додайте посилання для HR. Про "
                      "кожну зустріч нагадуємо один раз. Список зі строками:\n{link}"),
}


# The same event again for the same person and cycle: a letter with a slot of its own instead of 'once'.
_LATER = {
    LAUNCHED: ("Опитування «{cycle}»: для вас є ще форма",
               "В опитуванні «{cycle}» для вас додали ще одну або кілька форм. Відкрийте портал опитувань, щоб побачити їх "
               "у своєму списку:\n{link}"),
    ONE_TO_ONE: ("Ще звіти за опитуванням «{cycle}»: проведіть 1-2-1",
                 "HR перевірив ще звіти ваших підлеглих за опитуванням «{cycle}». Прочитайте їх, проведіть з кожною людиною "
                 "1-2-1 за результатами протягом 10 робочих днів і додайте посилання на самарі для HR. Список людей зі "
                 "строками:\n{link}"),
}
_LATER_EN = {
    LAUNCHED: ("The survey “{cycle}”: one more form for you",
               "One or more forms were added for you in the survey “{cycle}”. Open the survey portal to see them in your "
               "list:\n{link}"),
    ONE_TO_ONE: ("More reports of the review “{cycle}”: hold your 1-2-1s",
                 "HR has checked more reports of your direct reports for the survey “{cycle}”. Read them, hold a 1-2-1 about "
                 "the results with each person within 10 working days and add a link to its summary for HR. The list of "
                 "people with the terms:\n{link}"),
}


# A cycle with the new rules: the 1-2-1 starts when the report is opened, and HR sees only whether there is a link.
_OWNER = {
    ONE_TO_ONE: ("Звіти за опитуванням «{cycle}» відкрито: проведіть 1-2-1",
                 "Звіти ваших підлеглих за опитуванням «{cycle}» відкрито. Прочитайте їх і проведіть з кожною людиною 1-2-1 "
                 "за результатами протягом 10 робочих днів. Після зустрічі додайте посилання на самарі. HR бачить лише, чи "
                 "є посилання і чи працівник підтвердив зустріч. Список людей і поле для посилання:\n{link}"),
    ONE_TO_ONE_LATE: ("Нагадування: 1-2-1 за опитуванням «{cycle}»",
                      "Строк 1-2-1 за результатами опитування «{cycle}» (10 робочих днів) минув, а посилання на самарі є не "
                      "для всіх ваших підлеглих. Проведіть зустрічі, які лишилися, і додайте посилання. Про кожну зустріч "
                      "нагадуємо один раз. Список зі строками:\n{link}"),
}
_OWNER_EN = {
    ONE_TO_ONE: ("Reports of the review “{cycle}” are open: hold your 1-2-1s",
                 "The reports of your direct reports for the survey “{cycle}” have been opened. Read them and hold a 1-2-1 "
                 "about the results with each person within 10 working days. After the meeting add a link to its summary. HR "
                 "sees only whether there is a link and whether the person has confirmed. The list of people and the field "
                 "for the link:\n{link}"),
    ONE_TO_ONE_LATE: ("Reminder: the 1-2-1s for the survey “{cycle}”",
                      "The term of the 1-2-1s for the survey “{cycle}” (10 working days) has passed, and some of your direct "
                      "reports still have no link to a summary. Hold the meetings that are left and add the links. You are "
                      "reminded of each meeting once. The list with the terms:\n{link}"),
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
    LISTS_WAIT: ("The survey “{cycle}”: lists of peers wait for you",
                 "The survey “{cycle}” has started, but lists of peers that need your approval still wait. The peers on such "
                 "a list get no form until it is approved, and after the deadline it can no longer be approved. Look at the "
                 "lists and approve them:\n{link}"),
    CHOOSE_PEERS: ("The survey “{cycle}”: choose your colleagues",
                   "In the survey “{cycle}” you are to choose the colleagues who will give you feedback. Open the page, "
                   "make or confirm your list:\n{link}"),
    APPROVE_LIST: ("The survey “{cycle}”: approve a list of colleagues",
                   "In the survey “{cycle}” a list of colleagues waits for your approval. The colleagues on such a list get no "
                   "form until it is approved:\n{link}"),
    LOW_PARTICIPATION: ("The survey “{cycle}”: few forms are filled in",
                        "Few forms are filled in so far in the survey “{cycle}”. Please remind your team about the "
                        "survey:\n{link}"),
    REPORT_RECEIVED: ("A report of the survey “{cycle}” is available to you",
                      "A report of the survey “{cycle}” is available to you on the survey portal:\n{link}"),
    ACCESS_APPROVAL: ("The survey “{cycle}” is launched: who sees the reports",
                      "The survey “{cycle}” is launched, and it records that you approved who sees the reports. Check the "
                      "list below. If you did not approve it or something is wrong, tell HR and the company owner."
                      "\n{link}"),
    ONE_TO_ONE: ("The review “{cycle}” is finished: hold your 1-2-1s",
                 "Collecting answers for the survey “{cycle}” is over and HR has checked the reports of your direct "
                 "reports. Read them and hold a 1-2-1 about the results with each person within 10 working days. After "
                 "the meeting add a link to its summary: HR is waiting for it. The person confirms the meeting on the "
                 "portal once HR has opened the report to them. The list of people and the field for the link:\n{link}"),
    ONE_TO_ONE_LATE: ("Reminder: the 1-2-1s for the survey “{cycle}”",
                      "The term of the 1-2-1s for the survey “{cycle}” (10 working days) has passed, and some of your "
                      "direct reports still have no link to a summary. Hold the meetings that are left and add the links "
                      "for HR. You are reminded of each meeting once. The list with the terms:\n{link}"),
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


def _when(deadline: datetime, en: bool) -> str:
    return deadline.astimezone(KYIV).strftime("%d.%m.%Y %H:%M") + (" (Kyiv time)" if en else " (за Києвом)")


def _name(cycle_name: str) -> str:
    return " ".join((cycle_name or "").split())


# What an admin's letter says about a cycle: the answer of `reminder_fill_range` (0140), never a number.
_RANGES = {"few": "людей замало, щоб назвати навіть приблизну частку", "none": "частку надісланих форм ще не пораховано",
           "less": "надіслано менше половини форм", "half": "надіслано близько половини форм або більше",
          "low": "надіслано 40% форм або менше", "enough": "надіслано понад 40% форм"}
_RANGES_EN = {"few": "too few people to name even a rough share", "none": "the share of sent forms is not counted yet",
              "less": "less than half of the forms are in", "half": "about half of the forms or more are in",
              "low": "40% of the forms or fewer are in", "enough": "more than 40% of the forms are in"}


def _admin_text(admin: list[dict], admin_link: str, en: bool) -> str:
    ranges = _RANGES_EN if en else _RANGES
    lines = []
    for c in admin:
        when = f", {'deadline' if en else 'дедлайн'} {_when(c['deadline'], en)}" if c["deadline"] else ""
        name = f"“{_name(c['name'])}”" if en else f"«{_name(c['name'])}»"
        lines.append(f"- {name}: {ranges.get(c['range'], ranges['few'])}{when}")
        if c.get("lists_wait") and c.get("no_rating"):  # that some wait, never whose or how many
            lines.append("  Some lists of colleagues are still waiting for approval: without an approval or a later deadline "
                         "these people will not be rated." if en else
                         "  Деякі списки колег досі чекають на погодження: без погодження або продовження дедлайну цих людей "
                         "не оцінять.")
        elif c.get("lists_wait"):
            lines.append("  Some lists of peers are not approved yet: these peers have no form. After the deadline they can no "
                         "longer be approved." if en else
                         "  Є ще не погоджені списки колег: ці колеги не мають форм. Після дедлайну погодити їх уже не можна.")
    if en:
        return ("For the surveys administrator. Today is a reminder day: people with unfinished forms get a letter.\n"
                + "\n".join(lines) + "\nNames and exact numbers are left out on purpose. The progress page:\n" + admin_link)
    return ("Для адміністратора опитувань. Сьогодні день нагадувань: лист отримують ті, в кого лишилися незаповнені форми.\n"
            + "\n".join(lines) + "\nІмен і точних чисел тут немає навмисно. Сторінка «Прогрес»:\n" + admin_link)


def render_letter(own: list[dict], admin: list[dict], link: str, admin_link: str, lang: str = "uk",
                  low: list[str] = (), home_link: str = "") -> tuple[str, str]:
    """(subject, text) of the one reminder letter a person gets on a day. `own` = the reader's own unfinished cycles
    ({kind, name, open_forms, deadline, passed}), `admin` = the cycles an admin is told about ({name, range, deadline, lists_wait,
    no_rating = the cycle gives out no form about a person before their list is approved}). `low` = names of the cycles
    where few forms are filled in (0203), said to a manager; `home_link` is the link under each."""
    en = lang == "en"
    parts, subject = [], None
    if len(own) == 1:
        c = own[0]
        subject, text = render(c["kind"], c["name"], link, lang=lang, open_forms=c["open_forms"], deadline=c["deadline"])
        if c["passed"]:
            text += ("\n\nThe deadline has passed, but answers are accepted until the survey is closed." if en
                     else "\n\nДедлайн минув, але відповіді ще приймаються, доки опитування не закрито.")
        parts.append(text)
    elif own:
        subject = f"Reminder: {len(own)} surveys are waiting for you" if en else f"Нагадування: на вас чекають опитування ({len(own)})"
        lines = []
        for c in own:
            name = f"“{_name(c['name'])}”" if en else f"«{_name(c['name'])}»"
            bits = []
            if c["open_forms"]:
                bits.append(f"your forms still to fill in: {c['open_forms']}" if en else f"ваших незаповнених форм: {c['open_forms']}")
            if c["passed"]:
                bits.append("the deadline has passed, answers are still accepted" if en
                            else "дедлайн минув, відповіді ще приймаються")
            elif c["deadline"]:
                bits.append(("deadline " if en else "дедлайн ") + _when(c["deadline"], en))
            lines.append(f"- {name}" + (": " + "; ".join(bits) if bits else ""))
        parts.append(("A reminder about your surveys. If you have not filled in your forms yet, do it on the portal (if you "
                      "have already filled them in, just ignore this message):\n" if en else
                      "Нагадування про ваші опитування. Якщо ви ще не заповнили форми, зробіть це на порталі (якщо вже "
                      "заповнили, просто проігноруйте це повідомлення):\n") + "\n".join(lines) + "\n" + link)
    if admin:
        subject = subject or ("Reminder day in your surveys" if en else "День нагадувань в опитуваннях")
        parts.append(_admin_text(admin, admin_link, en))
    for cycle_name in low:
        low_subject, text = render(LOW_PARTICIPATION, cycle_name, home_link, lang=lang)
        subject = subject or low_subject
        parts.append(text)
    return subject, "\n\n----------\n\n".join(parts)


_FACTS = {
    "uk": ("Запустив(ла): {who}", "HR, хто бачить оцінки", "ніхто", " (сам(а) додав(ла) себе до списку)",
           "Інші названі отримувачі (кількість звітів)", "нікого", "звіт про: {about}",
           "Винятки: рядок керівника захищеної людини веде не її керівник із довідника", "{person}: {manager}",
           "Звіт отримує керівник, який не є прямим керівником із довідника", " (другий керівник)",
           "у довіднику: {boss}",
           "Керівника вписано вручну на «Співробітники»",
           {"self": "людина сама вписала себе керівником", "admin": "вписано адміністратором цього циклу",
            "administers": "керівник адмініструє цей цикл"}),
    "en": ("Launched by: {who}", "HR who see the scores", "nobody", " (put themself on the list)",
           "Other named recipients (number of reports)", "nobody", "the report about: {about}",
           "Exceptions: the manager row of a protected person is not held by their manager in the directory",
           "{person}: {manager}",
           "A report goes to a manager who is not the direct manager in the directory", " (second manager)",
           "in the directory: {boss}",
           "The manager was set by hand on “Employees”",
           {"self": "the manager named themself", "admin": "set by an administrator of this cycle",
            "administers": "the manager administers this cycle"}),
}


def access_lines(facts: dict, lang: str = "uk") -> str:
    """The part of the approver's letter made from `access_facts`: names and numbers of reports, never a score."""
    who, hr, no_hr, itself, named, no_named, about, exceptions, pair, changed, second, instead, by_hand, why = _FACTS["en" if lang == "en" else "uk"]
    out = [who.format(who=facts.get("launcher") or "-"), "", hr + ":"]
    out += [f"- {h['name']}{itself if h['self'] else ''}" for h in facts["hr"]] or [f"- {no_hr}"]
    out += ["", named + ":"]
    out += [f"- {r['name']}: {r['n']}" + (f", {about.format(about=r['about'])}" if r["about"] else "")
            for r in facts["named"]] or [f"- {no_named}"]
    if facts["exceptions"]:
        out += ["", exceptions + ":"] + ["- " + pair.format(**e) for e in facts["exceptions"]]
    if facts.get("changed"):
        out += ["", changed + ":"] + [f"- {pair.format(**e)}{second if e['second'] else ''} "
                                      f"({instead.format(boss=e['directory'])})" for e in facts["changed"]]
    if facts.get("by_hand"):
        out += ["", by_hand + ":"] + [f"- {pair.format(**e)} ({why[e['why']]})" for e in facts["by_hand"]]
    return "\n".join(out)


def is_later(kind: str, slot: str) -> bool:
    return kind in _LATER and slot != ONE_SHOT_SLOT


# A cycle with the new rules: the launch letter says where the counting of scores is told, before anybody answers.
_SCORING = "\n\nЯк рахуються оцінки, можна прочитати до відповіді: кожна форма, блок «Як рахуються оцінки»: {link}"
_SCORING_EN = ("\n\nHow the scores are counted can be read before you answer: in each form, the block “How the scores are "
               "counted”: {link}")


# A cycle whose forms about a person go out together (0195): until their list is approved, not one of them.
_TOGETHER = {
    LISTS_WAIT: ("Опитування «{cycle}»: списки колег чекають на вас",
                 "Опитування «{cycle}» розпочато, але списки колег, на які ви маєте погодитися, ще чекають. Доки список "
                 "людини не погоджено, жодна форма про неї не надсилається: ні самооцінка, ні керівнику, ні колегам, ні "
                 "підлеглим. Після дедлайну погодити список уже не можна. Перегляньте списки й погодьте їх:\n{link}"),
    APPROVE_LIST: ("Опитування «{cycle}»: погодьте список колег",
                   "В опитуванні «{cycle}» є список колег, який чекає на ваше погодження. Доки його не погоджено, жодна "
                   "форма про цю людину не надсилається: ні самооцінка, ні керівнику, ні колегам, ні підлеглим:\n{link}"),
}
_TOGETHER_EN = {
    LISTS_WAIT: ("The survey “{cycle}”: lists of peers wait for you",
                 "The survey “{cycle}” has started, but lists of peers that need your approval still wait. Until a person’s "
                 "list is approved, no form about them is sent: not the self assessment, not the manager’s, the peers’ or "
                 "the direct reports’. After the deadline a list can no longer be approved. Look at the lists and approve "
                 "them:\n{link}"),
    APPROVE_LIST: ("The survey “{cycle}”: approve a list of colleagues",
                   "In the survey “{cycle}” a list of colleagues waits for your approval. Until it is approved, no form about "
                   "this person is sent: not the self assessment, not the manager’s, the peers’ or the direct "
                   "reports’:\n{link}"),
}


def render(kind: str, cycle_name: str, link: str, real_run: bool = False, announce_place: str = "",
           lang: str = "uk", open_forms: int | None = None, deadline: datetime | None = None,
           two_managers: bool = False, later: bool = False, owner_rules: bool = False, confirm: bool = False,
           forms_link: str = "", together: bool = False) -> tuple[str, str]:
    """`later` = this person already had a letter of this kind about this cycle.
    (subject, plain text) in `lang` ('en', anything else is Ukrainian). Only the cycle name, the link, in the launch letter
    and a reminder the deadline and the reader's own count of open forms, and in a real cycle's launch mail the place of the code;
    whitespace in the name and the place is collapsed, so neither can add a line break."""
    en = lang == "en"
    texts = _TEXTS_EN if en else _TEXTS
    owner = (_OWNER_EN if en else _OWNER).get(kind) if owner_rules else None
    held = (_TOGETHER_EN if en else _TOGETHER).get(kind) if together else None
    subject, body = owner or held or ((_LATER_EN if en else _LATER).get(kind) if later else None) or texts[kind]
    name, place = (" ".join((s or "").split()) for s in (cycle_name, announce_place))
    text = body.format(cycle=name, link=link)
    if kind in (LAUNCHED, *REMINDER_KINDS) and deadline:
        when = deadline.astimezone(KYIV).strftime("%d.%m.%Y %H:%M")
        text += f"\n\nDeadline: {when} (Kyiv time)." if en else f"\n\nДедлайн: {when} (за Києвом)."
    if kind in REMINDER_KINDS and open_forms:  # the reader's own forms only
        text += (f"\n\nYour forms still to fill in: {open_forms}." if en
                 else f"\n\nНезаповнених форм у вас залишилося: {open_forms}.")
    if kind == REPORT_RELEASED and confirm:  # 0190: one letter, no separate request
        text += ("\n\nPlease confirm on the report page that you have read the report." if en
                 else "\n\nПідтвердьте, будь ласка, на сторінці звіту, що ви з ним ознайомилися.")
    if kind == LAUNCHED and two_managers:
        text += _TWO_MANAGERS_EN if en else _TWO_MANAGERS
    if kind == LAUNCHED and owner_rules and not later:
        text += (_SCORING_EN if en else _SCORING).format(link=forms_link or link)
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
