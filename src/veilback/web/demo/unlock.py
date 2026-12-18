"""TEST-ONLY demo state for the unlock screen (U1-U9, K): the key-holder ceremony is not built, so every state the
approved mock shows comes from here. Fake names, fake counts; nothing is read from or written to the database."""

HOLDERS = (
    {"initials": "ІЛ", "name": "Ірина Лозинська", "role": "Head of HR", "confirmed_at": "21 грудня 10:12"},
    {"initials": "Гд", "name": "Генеральний директор", "role": "CEO", "confirmed_at": "21 грудня 10:20"},
    {"initials": "МД", "name": "Мирослава Дяченко", "role": "Представник працівників", "confirmed_at": "21 грудня 10:30"},
)
# state -> how many holders have confirmed, and which ones (by index); the mock opens on `threshold`
STATES = {
    "waiting": {"title": "1 з 3", "confirmed": (0,), "after": False},
    "threshold": {"title": "2 з 3", "confirmed": (0, 2), "after": False},
    "done": {"title": "3 з 3 (потрібно 2)", "confirmed": (0, 1, 2), "after": True},
}
DEFAULT_STATE = "threshold"
STATE_LABELS = {"waiting": "Чекаємо тримачів", "threshold": "Поріг 2 з 3", "done": "Розблоковано"}
STEPS = (
    ("Ключ зібрано в памʼяті короткоживучого завдання", "21 грудня 10:31"),
    ("Розшифровано 389 відповідей, пораховано агрегати (k ≥ 3 для груп 360°)", "лише групи від k=3"),
    ("AI перефразував вільний текст у теми", "режим zero data retention"),
    ("Сирі рядки та ключ знищено", "21 грудня 10:34"),
)
COUNTS = {"issued": 412, "received": 389, "destroyed": 389}
CYCLE = "Річне ревʼю 360 · H2 2026 · цикл закрито 20 грудня"


def build(state):
    """The full view model for one demo state (an unknown name falls back to the mock's opening state)."""
    name = state if state in STATES else DEFAULT_STATE
    spec = STATES[name]
    holders = [dict(h, done=i in spec["confirmed"]) for i, h in enumerate(HOLDERS)]
    n = len(spec["confirmed"])
    return {"state": name, "count_text": spec["title"], "holders": holders, "threshold_met": n >= 2,
            "after": spec["after"], "steps_done": n >= 2, "steps": STEPS, "counts": COUNTS, "cycle": CYCLE,
            "switcher": [(k, v) for k, v in STATE_LABELS.items()]}
