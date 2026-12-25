"""Development tips of a 360 report: fixed rules over figures the report already shows. Pure logic, no I/O, no AI,
no comment text."""
from __future__ import annotations

from typing import Sequence

from veilback.i18n import tr

PICK = 2  # the two lowest topics
LOW, HIGH = 3.0, 4.0  # scale 1-5: below LOW, or from HIGH up
GAP = 0.5  # self minus others from which the difference gets its own action


def _level(mean: float) -> tuple[list[str], str]:
    """(two actions, the sign that they work) for the figure of one topic."""
    if mean < LOW:
        return ([tr("Разом із керівником вибрати одну робочу ситуацію з цієї теми й домовитися, як діяти наступного разу."),
                 tr("Попросити людину, у якої це виходить добре, показати на прикладі, і повторити її прийом у двох чи трьох ситуаціях.")],
                tr("Через один-два місяці керівник або колега називає приклад, де вийшло краще."))
    if mean < HIGH:
        return ([tr("Вибрати один тип ситуацій з цієї теми й перед кожною коротко записувати, що саме зробити інакше."),
                 tr("Раз на два тижні просити одну людину про короткий відгук щодо однієї конкретної ситуації.")],
                tr("У двох відгуках поспіль є приклад бажаної поведінки."))
    return ([tr("Закріпити те, що вже виходить: записати два приклади, де це спрацювало, і повторювати ті самі кроки."),
             tr("Взяти завдання, де ця сторона потрібна більше, ніж зазвичай, або допомогти з нею колезі.")],
            tr("Нова складніша ситуація пройшла без допомоги, а колега, якому допомагали, застосовує пораду."))


def tips(topics: Sequence[tuple[str, float | None, float | None]], places: int = 1) -> list[dict]:
    """`topics` = [(name, the others' figure or None when hidden, self minus others or None)] in form order. Tips for
    the two lowest shown figures (form order breaks a tie). Fewer than two shown figures: nothing to rank, no tips."""
    shown = [t for t in topics if t[1] is not None]
    if len(shown) < PICK:
        return []
    out = []
    for name, mean, gap in sorted(shown, key=lambda t: t[1])[:PICK]:
        actions, sign = _level(mean)
        if gap is not None and gap >= GAP:
            actions.append(tr("Самооцінка вища за оцінку інших: спитати двох людей, якої саме поведінки їм бракує."))
        elif gap is not None and gap <= -GAP:
            actions.append(tr("Інші оцінюють вище, ніж самооцінка: записати, що вже виходить, і обговорити це з керівником."))
        out.append({"name": name, "mean": f"{mean:.{places}f}", "actions": actions, "sign": sign})
    return out
