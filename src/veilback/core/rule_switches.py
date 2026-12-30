"""The registry of anonymity rule switches, and the one question a feature asks: `is_on(conn, cycle_id, code)`.

Every switch is off by default. A test cycle uses a switch that is on; a real cycle additionally needs the security
owner's confirmation, or it does not launch (migration 0325 enforces it in the database). What a cycle was launched
with never changes. Nothing else reads the switch tables: features ask `is_on`.

To build a feature: set `built=True` here and add `UPDATE rule_switch SET built = true WHERE code = '...';` in a
migration. To change what a rule allows: raise `version` here and in a migration; earlier confirmations stop counting.
A test compares both."""
from dataclasses import dataclass


@dataclass(frozen=True)
class Switch:
    code: str
    name: str  # short, shown on the page (translated where shown)
    changes: str  # one line for people: what is different when it is on
    version: int = 1
    built: bool = False


SWITCHES = (
    Switch("small_groups", "Малі групи",
           "Оцінки груп з 1–2 відповідями видно у звіті; кожного, хто відповідає, про це попереджають.", built=True),
    Switch("form_changes", "Зміни після запуску",
           "Людину можна прибрати з циклу, а помилкову форму скасувати; уже надіслана відповідь залишається врахованою.",
           built=True),
    Switch("files_within_rights", "Файли",
           "Кожен може зберегти як CSV або надрукувати те, що бачить на екрані, якщо рівень доступу циклу дозволяє "
           "експорт.", built=True),
    Switch("hr_full_report", "Повний звіт для HR",
           "Якщо людина відкрила звіт HR, HR бачить його повністю, з коментарями; автори знають про це наперед.",
           built=True),
    Switch("comments_summary", "Коментарі підсумком",
           "У справжньому циклі звіт показує загальний підсумок коментарів, а не самі тексти; "
           "коментар керівника показують дослівно, з підписом.", built=True),
    Switch("comments_compare", "Порівняння з оригіналами",
           "Пілот: коментарі як написано зберігаються без імен до обраної дати, щоб названі люди порівняли їх із "
           "підсумком ШІ.", built=True),
    Switch("comments_written", "Коментарі як написано",
           "У справжньому циклі звіт показує коментарі тими словами, якими їх написали; автора можуть упізнати."),
)
BY_CODE = {s.code: s for s in SWITCHES}


def is_on(conn, cycle_id, code: str) -> bool:
    """Is the switch on for this cycle? A draft: as it is now. A launched cycle: as it was at the launch.
    An unknown code is a mistake in the caller and raises KeyError."""
    switch = BY_CODE[code]
    row = conn.execute("SELECT rule_on(%s, %s) AS yes", (cycle_id, switch.code)).fetchone()
    return bool(row["yes"] if isinstance(row, dict) else row[0])
