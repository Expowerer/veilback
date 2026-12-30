"""Who takes part in a draft cycle and what each reviewed person's report will show (screen «Учасники»).

Pure logic, no I/O. The words follow the thresholds of `core/aggregate` (A1/A3): the self answer and a single
manager's answer are shown as one answer; every other group needs `MIN_K` answers to the question. Assigned people are
counted here, so a group of `MIN_K` or more still needs that many of them to answer."""
import re

from veilback.core.aggregate import ALL_GROUPS, GROUPS, MIN_K, SECOND, SMALL_GROUPS
from veilback.i18n import tr

GROUP_TITLES = {"self": "Самооцінка", "manager": "Керівник", "manager2": "Другий керівник", "peer": "Колеги",
                "report": "Підлеглі"}


_LETTERS = str.maketrans({"ґ": "г\uffff", "є": "е\uffff", "і": "и\uffff", "ї": "и\uffff\uffff"})


def name_key(name: str) -> str:
    """Sort key in the order of the Ukrainian alphabet: by code point ґ, є, і and ї would come after я."""
    return name.lower().translate(_LETTERS)


def group_outlook(group: str, assigned: int, outside: int = 0, small: bool = False) -> tuple[str, str]:
    """(chip class, plain words) for one group of one reviewed person with `assigned` approved reviewers, `outside` of
    them from outside the company (each raises the group's threshold by one)."""
    if not assigned:
        return "", tr("немає: нікого не призначено")
    if group in ("self", SECOND) or (group == "manager" and assigned == 1):
        return "ok", tr("покажеться, якщо буде відповідь (окрема відповідь)")
    if small and group in SMALL_GROUPS:
        if assigned < MIN_K:
            return "warn", tr("покажеться, якщо відповість хоч одна людина; відповідь легко вгадати")
        return "ok", tr("покажеться, якщо відповість хоч одна людина")
    need = MIN_K + outside
    why = tr(" (запрошених ззовні: {outside}, тому потрібно на стільки ж відповідей більше)", outside=outside) if outside else ""
    if assigned < need:
        return "warn", tr("буде приховано: призначено {assigned}, потрібно щонайменше {need}{why}", assigned=assigned, need=need, why=why)
    return "ok", tr("покажеться, якщо відповість щонайменше {need} із {assigned}{why}", need=need, assigned=assigned, why=why)


def build(rows, small: bool = False) -> dict:
    """`rows` = the cycle's participant rows with names: reviewee, reviewee_name, reviewer, reviewer_name, role,
    approved and, for a guest, `outside`. A reviewed person is one with a `self` row. Pending (not yet approved) colleagues are listed but not
    counted: they get no form until approved."""
    reviewed = {r["reviewee"]: r["reviewee_name"] for r in rows if r["role"] == "self"}
    people = []
    for email, name in sorted(reviewed.items(), key=lambda kv: (name_key(kv[1]), kv[0])):
        mine = [r for r in rows if r["reviewee"] == email]
        groups = []
        for g in ALL_GROUPS if any(r["role"] == SECOND for r in mine) else GROUPS:
            n = sum(1 for r in mine if r["role"] == g and r["approved"])
            out = sum(1 for r in mine if r["role"] == g == "peer" and r.get("outside"))
            cls, text = group_outlook(g, n, out, small)
            groups.append({"group": g, "title": tr(GROUP_TITLES[g]), "assigned": n, "outside": out, "cls": cls,
                           "text": text})
        reviewers = sorted(({"email": r["reviewer"], "name": r["reviewer_name"], "role": r["role"],
                             "title": tr(GROUP_TITLES[r["role"]]), "approved": r["approved"]}
                            for r in mine if r["role"] != "self"),
                           key=lambda r: (ALL_GROUPS.index(r["role"]), name_key(r["name"]), r["email"]))
        people.append({"email": email, "name": name, "groups": groups, "reviewers": reviewers})
    approved = [r for r in rows if r["approved"]]
    return {"people": people, "count": len(people), "answering": len({r["reviewer"].lower() for r in approved}),
            "forms": len(approved), "min_k": MIN_K, "small": small}


# Choosing people from the directory copy. `directory` = rows with email (lower case), name, department, manager (lower
# case or None).

MAX_LIST_CHARS, MAX_LIST_ITEMS = 40_000, 1_000


def _reports_of(directory) -> dict:
    known = {d["email"] for d in directory}
    below = {}
    for d in directory:
        if d["manager"] in known and d["manager"] != d["email"]:
            below.setdefault(d["manager"], []).append(d["email"])
    return below


def _branch(below: dict, head: str) -> set:
    """Everyone under `head`, all levels. A loop in the manager data ends: nobody is visited twice."""
    seen, todo = {head}, [head]
    while todo:
        for email in below.get(todo.pop(), ()):
            if email not in seen:
                seen.add(email)
                todo.append(email)
    return seen - {head}


def block(directory, head: str, with_head: bool) -> list[str]:
    if head not in {d["email"] for d in directory}:
        return []
    found = _branch(_reports_of(directory), head) | ({head} if with_head else set())
    return [d["email"] for d in directory if d["email"] in found]


def heads(directory) -> list[dict]:
    """People with somebody under them, each with the number of people in their branch (without themself)."""
    below = _reports_of(directory)
    return [{"email": d["email"], "name": d["name"], "below": len(_branch(below, d["email"]))}
            for d in directory if d["email"] in below]


def managers(directory) -> list[dict]:
    """Everybody with at least one direct report other than themself, as group members ({key, name})."""
    bosses = {d["manager"] for d in directory if d["manager"] and d["manager"] != d["email"]}
    return [{"key": d["key"], "name": d["name"]} for d in directory if d["email"] in bosses and d.get("key")]


def by_role(directory) -> tuple[list[str], list[str]]:
    """(managers, everybody else) as addresses. A manager has at least one direct report other than themself."""
    bosses = {d["manager"] for d in directory if d["manager"] and d["manager"] != d["email"]}
    return ([d["email"] for d in directory if d["email"] in bosses],
            [d["email"] for d in directory if d["email"] not in bosses])


def group_count(directory, members, picked) -> dict:
    """A group against the people picked (`picked` = addresses). Members are matched by person key, never by address.
    `emails` = the members in the directory today, `n` = how many of them are picked, `missing` = the names of the rest,
    `gone` = the names of members who are no longer in the directory."""
    by_key = {d["key"]: d for d in directory if d.get("key")}
    here = [by_key[m["key"]] for m in members if m["key"] in by_key]
    return {"emails": [d["email"] for d in here], "m": len(here), "n": sum(d["email"] in picked for d in here),
            "missing": [d["name"] for d in here if d["email"] not in picked],
            "gone": [m["name"] for m in members if m["key"] not in by_key]}


def normal(text: str) -> str:
    """For comparing names: case, repeated spaces and the kind of apostrophe do not matter."""
    return " ".join(text.translate(str.maketrans("\u2019\u02bc\u2018`", "''\''")).split()).casefold()


def match_list(directory, text: str):
    """A pasted list (lines, commas or semicolons) of work addresses or full names -> (found addresses, items that match
    nobody, items that match more than one person with those people). Only a whole address or a whole name matches."""
    by_email = {d["email"]: d for d in directory}
    by_name = {}
    for d in directory:
        by_name.setdefault(normal(d["name"]), []).append(d)
    found, unknown, ambiguous = {}, [], []
    items = dict.fromkeys(i.strip() for i in re.split(r"[\r\n,;\t]+", text) if i.strip())
    for item in list(items)[:MAX_LIST_ITEMS]:
        address = re.search(r"<\s*([^<>\s]+@[^<>\s]+)\s*>", item)
        if address or "@" in item:
            hits = [d for d in [by_email.get((address[1] if address else item).lower())] if d]
        else:
            hits = by_name.get(normal(item), [])
        if len(hits) == 1:
            found[hits[0]["email"]] = None
        elif hits:
            ambiguous.append({"line": item, "people": hits})
        else:
            unknown.append(item)
    return list(found), unknown, ambiguous


def table(directory, rows, small: bool = False) -> dict:
    """`build` plus what one line of the table of chosen people shows."""
    info = {d["email"]: d for d in directory}
    out = build(rows, small)
    for person in out["people"]:
        own = info.get(person["email"].lower())
        assigned = {g["group"]: g["assigned"] for g in person["groups"]}
        boss = next((r for r in person["reviewers"] if r["role"] == "manager"), None)
        manager = boss["email"].lower() if boss else ""
        peers_need = MIN_K + (0 if small else next(g["outside"] for g in person["groups"] if g["group"] == "peer"))
        second = next((r for r in person["reviewers"] if r["role"] == SECOND), None)
        person.update(second=second["email"].lower() if second else "", second_name=second["name"] if second else "")
        usual = own["manager"] if own and own["manager"] in info and own["manager"] != own["email"] else ""
        person.update(key=person["email"].lower(), department=own["department"] if own else "", manager=manager,
                      manager_name=boss["name"] if boss else "", changed=bool(own) and manager != usual,
                      peers=assigned["peer"], reports=assigned["report"], peers_low=assigned["peer"] < peers_need,
                      peers_need=peers_need,
                      reports_low=0 < assigned["report"] < MIN_K,
                      pending=sum(1 for r in person["reviewers"] if not r["approved"]))
    return out
