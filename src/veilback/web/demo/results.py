"""TEST-ONLY demo data for the results screen. Used only where there is no table behind a block:
the 9-box positions (nothing stores potential), and the other tabs when the test database has no aggregated cycle yet.
Never used on a real launch (the screen checks `settings.test_mode` first). Fake names, fake numbers."""

CYCLE_NAME = "TEST Річне ревʼю 360 · H2 2026"
COMPETENCIES = ["Комунікація", "Взаємодія", "Результат", "Планування", "Ініціатива", "Клієнт", "Розвиток", "Якість", "Відгуки"]
HEAT_VALUES = [3.3, 3.8, 4.3, 3.5, 4.0, 4.5, 3.7, 4.2, 3.4]  # rotated per team, as in the approved mock
TEAMS = [("Backend", 14), ("Frontend", 10), ("QA", 8), ("Mobile", 7), ("Дизайн", 5), ("DevOps", 4), ("Продукт", 3),
         ("HR і фінанси", 5), ("Аналітика", 2)]

# 9-box rows from the top (high result first); columns from the left (low potential first): (title, people, tone)
NINE_BOX = [
    [("Потенційні зірки", 5, "g"), ("Зірки", 4, "g"), ("Ключові гравці", 3, "g")],
    [("Недореалізований потенціал", 6, "y"), ("Стабільні виконавці", 18, "y"), ("Сильні виконавці", 9, "g")],
    [("Ризик", 2, "r"), ("Потребує підтримки", 5, "y"), ("Фахівці", 6, "y")],
]
# name, self, manager, peers, calculated, calibrated, reason
CALIBRATION = [
    ("Тест Один", 4.5, 4.2, 4.2, 4.3, 4.3, ""), ("Тест Два", 4.2, 4.0, 4.1, 4.1, 4.1, ""),
    ("Тест Три", 4.4, 3.4, 3.7, 3.8, 3.6, "Вирівнювання з командою QA"), ("Тест Чотири", 4.7, 4.4, 4.5, 4.5, 4.5, ""),
    ("Тест Пʼять", 3.9, 4.0, 3.9, 3.9, 4.0, "Додатковий контекст по проєкту"),
]
RELEASE = [("Тест Один", True), ("Тест Два", True), ("Тест Три", True), ("Тест Чотири", True), ("Тест Пʼять", False),
           ("Тест Шість", False)]
