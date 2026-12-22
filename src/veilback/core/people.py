"""Who takes part in a draft cycle and what each reviewed person's report will show (screen «Учасники»).

Pure logic, no I/O. The words follow the thresholds of `core/aggregate` (A1/A3): the self answer and a single
manager's answer are shown as one answer; every other group needs `MIN_K` answers to the question. Assigned people are
counted here, so a group of `MIN_K` or more still needs that many of them to answer."""
from veilback.core.aggregate import GROUPS, MIN_K

GROUP_TITLES = {"self": "Самооцінка", "manager": "Керівник", "peer": "Колеги", "report": "Підлеглі"}


def group_outlook(group: str, assigned: int) -> tuple[str, str]:
    """(chip class, plain words) for one group of one reviewed person with `assigned` approved reviewers."""
    if not assigned:
        return "", "немає: нікого не призначено"
    if group == "self" or (group == "manager" and assigned == 1):
        return "ok", "покажеться, якщо буде відповідь (окрема відповідь)"
    if assigned < MIN_K:
        return "warn", f"буде приховано: призначено {assigned}, потрібно щонайменше {MIN_K}"
    return "ok", f"покажеться, якщо відповість щонайменше {MIN_K} із {assigned}"


def build(rows) -> dict:
    """`rows` = the cycle's participant rows with names: reviewee, reviewee_name, reviewer, reviewer_name, role,
    approved. A reviewed person is one with a `self` row. Pending (not yet approved) colleagues are listed but not
    counted: they get no form until approved."""
    reviewed = {r["reviewee"]: r["reviewee_name"] for r in rows if r["role"] == "self"}
    people = []
    for email, name in sorted(reviewed.items(), key=lambda kv: (kv[1].lower(), kv[0])):
        mine = [r for r in rows if r["reviewee"] == email]
        groups = []
        for g in GROUPS:
            n = sum(1 for r in mine if r["role"] == g and r["approved"])
            cls, text = group_outlook(g, n)
            groups.append({"group": g, "title": GROUP_TITLES[g], "assigned": n, "cls": cls, "text": text})
        reviewers = sorted(({"email": r["reviewer"], "name": r["reviewer_name"], "role": r["role"],
                             "title": GROUP_TITLES[r["role"]], "approved": r["approved"]}
                            for r in mine if r["role"] != "self"),
                           key=lambda r: (GROUPS.index(r["role"]), r["name"].lower(), r["email"]))
        people.append({"email": email, "name": name, "groups": groups, "reviewers": reviewers})
    approved = [r for r in rows if r["approved"]]
    return {"people": people, "count": len(people), "answering": len({r["reviewer"].lower() for r in approved}),
            "forms": len(approved), "min_k": MIN_K}
