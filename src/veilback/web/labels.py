"""The Ukrainian words for values the code stores in English: statuses, pulse scales and thresholds, unlock results,
refusals of page routes, and dates. One place; templates reach them through `install` (globals and filters)."""
from datetime import date

from veilback.i18n import lang, tr


class Translated(dict):
    """A table of Ukrainian words that reads in the request's language: keys stay as they are, values pass `tr`."""

    def __getitem__(self, key):
        value = super().__getitem__(key)
        return tuple(tr(x) for x in value) if isinstance(value, tuple) else tr(value)

    def get(self, key, default=None):
        return self[key] if key in self else default

    def values(self):
        return [self[k] for k in self]

    def items(self):
        return [(k, self[k]) for k in self]


# cycle.status -> (chip class, label)
# One colour (one css class, `.chip.st-*` in surveys.css) and one word per status; no two statuses share either.
STATUS = Translated({"draft": ("st-draft", "Чернетка"), "launched": ("st-launched", "Триває збір"),
                     "closed": ("st-closed", "Збір завершено"), "released": ("st-released", "Звіти відкрито"),
                     "abandoned": ("st-abandoned", "Скасовано")})
SCALES = Translated({"nps11": "шкала 0-10", "agree5": "шкала 1-5"})
THRESHOLDS = Translated({"k_total": "мінімум відповідей на хвилю", "k_seg": "мінімум відповідей у підрозділі",
                         "k_theme": "мінімум відповідей для теми", "k_delta": "мінімальна різниця для порівняння хвиль"})
# unlock_window.result_message (jobs/unlock_worker.py and jobs/aggregate_destroy.py)
RESULTS = Translated({
    "reports built, raw answers destroyed": "звіти створено, окремі відповіді знищено",
    "the shares do not rebuild this cycle's key": "частини ключа не відновлюють ключ цього циклу; нічого не змінено",
    "the run was refused, nothing changed": "підсумок не виконано; нічого не змінено",
    "conflicting answers: possible tampering, nothing changed":
        "відповідей більше, ніж призначено: можливе втручання; нічого не змінено",
    "too many submissions fail the schema: possible form or schema bug, nothing changed":
        "забагато відповідей не читається: можлива помилка форми; нічого не змінено",
    "window expired": "вікно минуло",
    "the window key was replaced: the window is closed, nothing changed":
        "ключ вікна підмінили: вікно закрито, нічого не змінено. Повідомте того, хто обслуговує сервер",
    "AI limit too low for the summaries: nothing changed, open the reports again after it is raised":
        "звіти не відкрито: замалий ліміт запитів до ШІ. Нічого не змінено й не знищено; відкриття можна повторити, "
        "коли ліміт збільшать",
    "no AI key for the summaries of the comments: nothing changed, open the reports again after it is set":
        "звіти не відкрито: для сервісу ШІ не задано ключ, тому узагальнити коментарі нічим. Нічого не змінено й не знищено. "
        "Попросіть того, хто обслуговує сервер, задати ключ, і відкрийте звіти ще раз",
    "the AI service failed: nothing changed, open the reports again later":
        "звіти не відкрито: сервіс ШІ не відповів. Нічого не змінено й не знищено; відкриття можна повторити пізніше",
})

# HTTPException details of the /app page routes (400, 409, 422)
ERRORS = {
    "the cycle is not a draft": "Цикл уже не чернетка: змінити його не можна.",
    "the cycle is not launched": "Цикл не запущений: ця дія доступна лише під час збору відповідей.",
    "the cycle is not closed": "Ця дія доступна лише після закриття циклу.",
    "the cycle is not aggregated yet": "Результати циклу ще не відкриті.",
    "the cycle is not fully released": "Звіти циклу ще не всі опубліковані.",
    "the cycle is no longer open": "Цикл уже не відкритий.",
    "the wave is not launched": "Хвиля не запущена: закрити її не можна.",
    "the report is already released": "Звіт уже опубліковано: змінити доступ керівника не можна.",
    "reviewee and manager email are required": "Вкажіть працівника й email керівника.",
    "the manager is not in the directory": "Такої людини немає в довіднику: доступ можна дати лише людині з довідника.",
    "a person cannot be their own manager": "Працівник не може бути власним керівником.",
    "no manager in the directory": "У довіднику в цього працівника немає керівника, повернути нема кого.",
    "the report is not checked yet": "Спершу перевірте звіт і позначте його перевіреним: відкриваються лише перевірені.",
    "the report is not waiting for a check": "Звіт уже позначено або відкрито. Оновіть сторінку звіту.",
    "the cycle has no report waiting for a check": "У цьому циклі немає звітів, які чекають перевірки.",
    "choose at least one report": "Позначте хоча б один звіт у списку.",
    "the description is too long": "Загальний опис задовгий: до 4000 символів.",
    "the recommendation is too long": "Рекомендація задовга: до 2000 символів у кожному полі.",
    "a link starts with http:// or https://": "Посилання має починатися з http:// або https:// і бути без пробілів.",
    "reviewee or all is required": "Оберіть, чий звіт опублікувати.",
    "cannot add": "Колегу не додано: цикл уже закрито, людини немає серед учасників або список щойно змінився.",
}
ERROR_BY_STATUS = {400: "Запит неповний або неправильний: перевірте введене й спробуйте ще раз.",
                   409: "Дію зараз виконати не можна: стан змінився. Оновіть попередню сторінку.",
                   422: "У формі бракує даних або вони в неправильному форматі."}


def error_text(status: int, detail) -> str:
    """A plain sentence for the person: the known one, a detail already written as a sentence, else by status."""
    detail = detail if isinstance(detail, str) else ""
    if detail in ERRORS:
        return tr(ERRORS[detail])
    if any("а" <= ch <= "я" for ch in detail.lower()):
        return tr(detail)  # a Ukrainian constant (e.g. core/cycle_kind) gets its English text here
    if lang() == "en" and detail[:1].isupper() and " " in detail:
        return detail  # already translated where it was raised; machine details start lowercase
    return tr(ERROR_BY_STATUS.get(status, ERROR_BY_STATUS[400]))


def status_chip(status) -> tuple[str, str]:
    return STATUS.get(status, ("", status))


def cycle_chip(cycle) -> tuple[str, str]:
    """The status of a 360 cycle; a draft open for choosing peers (0083) is a stage of its own."""
    if cycle["status"] == "draft" and cycle.get("peers_open") and cycle.get("reviewer_mode") != "admin":
        return "st-peers", tr("Вибір колег")
    if cycle["status"] in ("launched", "closed") and (cycle.get("cancelling") or cycle.get("cancel_reason")):
        return "st-cancelling", tr("Скасовується")
    return status_chip(cycle["status"])


def ua_date(value) -> str:
    """dd.mm.yyyy from a date, datetime or ISO text; anything else unchanged."""
    if isinstance(value, str):
        try:
            value = date.fromisoformat(value[:10])
        except ValueError:
            return value
    return value.strftime("%d.%m.%Y") if isinstance(value, date) else (value or "")


def install(env) -> None:
    env.globals.update(status_chip=status_chip, cycle_chip=cycle_chip, scale_labels=SCALES, threshold_labels=THRESHOLDS)
    env.filters.update(ua_date=ua_date, result_text=lambda m: RESULTS.get(m, m))
