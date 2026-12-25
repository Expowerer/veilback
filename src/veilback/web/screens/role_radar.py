"""The radar of a role (heat map screen, HR only): the mean topic figures of the people of one role next to those of
everybody in the cycle. HR may open every report of a released cycle, so nothing here can be worked out that HR cannot read;
a figure still needs `MIN_PEOPLE` people. The directory has no job titles: a role is one of HR's own groups («Групи»), the
people who have direct reports today, or the people who have none."""
from veilback.core.cycle_compare import MIN_PEOPLE, mean
from veilback.i18n import tr
from veilback.web.screens.people_map import figures, value
from veilback.web.screens.report import draw_radar, short_title

MANAGERS, OTHERS = "managers", "others"


def options(groups) -> list[tuple[str, str]]:
    return [(MANAGERS, tr("Керівники: мають прямих підлеглих")), (OTHERS, tr("Працівники без підлеглих")),
            *((g["id"], g["name"]) for g in groups)]


def members(role, groups, managers, people) -> set | None:
    """The person keys of a role among `people`, or None for a role that is not in the list."""
    if role == MANAGERS:
        return people & managers
    if role == OTHERS:
        return people - managers
    group = next((g for g in groups if g["id"] == role), None)
    return None if group is None else people & {m["key"] for m in group["members"]}


def _means(rows) -> list[float | None]:
    got = [[v for v in column if v is not None] for column in zip(*rows, strict=True)]
    return [mean(values) if len(values) >= MIN_PEOPLE else None for values in got]


def role_radar(title, keys, reports, form) -> dict:
    """`reports` = {person key: payload} of the whole cycle. {"people", "few", "chart" (None below three topics), "rows"}."""
    if len(keys) < MIN_PEOPLE:
        return {"title": title, "people": len(keys), "few": True, "chart": None, "rows": []}
    made = {k: figures(p, form)["columns"] for k, p in reports.items()}
    names = [short_title(None, name) for name, _, _ in next(iter(made.values()))]
    role = _means([[value(c) for _, _, c in made[k]] for k in keys])
    every = _means([[value(c) for _, _, c in columns] for columns in made.values()])
    chart = draw_radar([(n, n) for n in names], [("manager", title, role), ("avg", tr("Усі в циклі"), every)]) \
        if len(names) >= 3 else None
    return {"title": title, "people": len(keys), "few": False, "chart": chart,
            "rows": [{"name": n, "role": None if a is None else f"{a:.2f}", "every": None if b is None else f"{b:.2f}"}
                     for n, a, b in zip(names, role, every)]}
