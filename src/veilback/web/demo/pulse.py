"""Demo data for the pulse screens (mock pulse-builder / pulse-form / pulse-results). There is no pulse feature, no
table and no aggregation behind it: every number here is invented, shown only when settings.test_mode is true, and
every block that uses it carries the «демо-дані» chip. Nothing here claims an anonymity guarantee."""
import math

TEMPLATES = (
    ("eNPS", "Одне питання 0-10 + «чому?»", "2 питання", False),
    ("Пульс місяця", "eNPS + 3 питання залученості + відкрите питання", "5 питань", True),
    ("Залученість (engagement)", "Розширене опитування за 6 темами", "24 питання", False),
    ("Онбординг, 30 днів", "Для нових співробітників", "8 питань", False),
    ("Після релізу / проєкту", "Швидкий зворотний звʼязок", "6 питань", False),
    ("Порожнє опитування", "Почніть із нуля", "0 питань", False),
)
SETTINGS = {"name": "Пульс грудня + eNPS", "audience": "Уся компанія (58)", "until": "2026-12-18", "k": 4}

NPS_QUESTION = "Наскільки ймовірно, що ви порекомендуєте {org} як місце роботи другу чи колезі?"  # {org} = the host brand (Branding.org_acc)
FIVE_QUESTIONS = ("Я розумію, як моя робота впливає на результати компанії",
                  "Мені вистачає ресурсів і часу для якісної роботи",
                  "Я можу відкрито говорити про проблеми з керівником")
OPEN_QUESTION = "Що одне покращило б вашу роботу найбільше?"

ENPS = {"score": 32, "promoters": 49, "passive": 34, "detractors": 17, "answered": 49, "total": 58, "pct": 84,
        "finished": "18 грудня"}
TREND = (("Вер", 18), ("Жов", 24), ("Лис", 27), ("Гру", 32))
# (segment, n, eNPS or None = hidden: too few answers)
SEGMENTS = (("Backend", 14, 41), ("Frontend", 10, 35), ("QA", 8, 28), ("Mobile", 7, 20), ("Дизайн", 5, 38),
            ("DevOps", 4, 25), ("Продукт", 3, None), ("HR і фінанси", 5, 30), ("Аналітика", 2, None))
THEMES = (("Хочуть більше прозорості щодо кар'єрного росту", 14), ("Навантаження перед релізами нерівномірне", 11),
          ("Високо цінують гнучкий графік і команду", 9), ("Потрібні сучасніші тестові стенди", 5))


def gauge(score):
    """Half-circle gauge (-100..+100): three arcs and a needle, numbers computed server-side as in the mock."""
    cx, cy, r = 130, 130, 100

    def pt(v, rad=r):
        a = math.pi * (1 - (v + 100) / 200)
        return round(cx + rad * math.cos(a), 1), round(cy - rad * math.sin(a), 1)

    arcs = []
    for lo, hi, colour in ((-100, -33, "#e5484d"), (-33, 33, "#e9c13b"), (33, 100, "#2fa86a")):
        (x1, y1), (x2, y2) = pt(lo), pt(hi)
        arcs.append({"d": f"M{x1},{y1} A{r},{r} 0 0 1 {x2},{y2}", "colour": colour})
    nx, ny = pt(score, 72)
    return {"arcs": arcs, "nx": nx, "ny": ny, "cx": cx, "cy": cy}


def trend_points(trend=TREND):
    return [{"x": 40 + i * 70, "y": round(130 - v / 40 * 100), "v": v, "label": m} for i, (m, v) in enumerate(trend)]
