"""The trial cycle on yourself (migration 0231): the made-up people, the pages it is reached through, and its next step.
Pure, no imports. A made-up person is an address in the reserved domain below: the database accepts it only in a trial
cycle and never in the directory."""

DOMAIN = "trial.invalid"  # RFC 2606 .invalid: never a mailbox, so never a directory person
DAYS = 14

# (address, name, role towards the person on trial)
MANAGER = ("probnyi.kerivnyk@" + DOMAIN, "Пробний керівник", "manager")
PEERS = tuple((f"probna.kolega.{n}@{DOMAIN}", name, "peer") for n, name in enumerate(
    ("Пробна колега 1", "Пробна колега 2", "Пробна колега 3", "Пробна колега 4", "Пробна колега 5"), 1))
MIN_PEERS = 3  # a group is shown from 3 answers: with fewer the trial report would have no colleagues
NAMES = {address: name for address, name, _ in (MANAGER, *PEERS)}

# Short sample questions for a trial without a chosen draft: (title, text, competency)
SAMPLE = (
    ("Результат", "Доводить роботу до кінця у погоджені строки.", "Результат"),
    ("Співпраця", "Ділиться інформацією й допомагає колегам.", "Співпраця"),
    ("Зворотний звʼязок", "Приймає зауваження і враховує їх.", "Співпраця"),
    ("Розвиток", "Вчиться нового і застосовує це в роботі.", "Розвиток"),
)


def made_up(address) -> bool:
    return str(address).lower().endswith("@" + DOMAIN)


def route_allowed(path: str) -> bool:
    """The routes through which the owner of a trial reaches it, fail closed: the trial page and the pages of a person who
    answers and reads. No administration, opening, result or sharing page knows a trial."""
    if path == "/app/admin/trial" or path.startswith("/app/admin/trial/"):
        return True
    return path.startswith(("/app/reports/", "/app/cycles/", "/app/reviews")) and "/share" not in path


def stage(status: str, listed: bool, reports: int, unchecked: int, unreleased: int) -> str:
    """Where the trial stands: peers, launch, answer, open, check, publish or read."""
    if status == "draft":
        return "launch" if listed else "peers"
    if status == "launched":
        return "answer"
    if not reports:
        return "open"
    if unchecked:
        return "check"
    return "publish" if unreleased else "read"
