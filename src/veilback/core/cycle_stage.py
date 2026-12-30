"""Where a 360 cycle is and what its reader does next (the frame of the cycle page and the list of cycles).

Pure logic, no I/O. Nothing here takes a number of answers or a name: the stage moves with the status of the cycle and
with what HR and the administrator did, never with one person's answer. The texts live in `web/cycle_frame`."""
from typing import NamedTuple

STAGES = ("preparation", "collecting", "opening", "check", "open")
TABS = ("questions", "people", "rules", "progress", "reports")
ADMIN_TABS = TABS                          # the administrator of this cycle
HR_TABS = ("progress", "reports")          # HR without the administrator right
AFTER_LAUNCH = ("progress", "reports")     # nothing to show for a draft
# everything that stops the launch of a draft, in the order it is told (`launch_blockers` decides which apply)
DECISIONS = ("questions", "open_question", "people", "two_managers", "no_forms", "deadline", "deadline_passed", "access",
             "access_cleared", "approver_gone", "approver_same", "undecided", "protected", "real_text", "no_ai_key", "rules_unconfirmed")


class Facts(NamedTuple):
    """`missing` = codes of `DECISIONS` (a draft). `has_reports` = the results have been opened. The report counts are
    read only after that: `unchecked` waits for HR's check, `unopened` is not open to anybody yet."""
    status: str
    cancelling: bool = False
    archived: bool = False
    access_closed: bool = False
    missing: tuple = ()
    lists_wait: bool = False
    deadline: str = "none"  # none | ahead | passed
    has_reports: bool = False
    report_check: bool = False
    unchecked: int = 0
    unopened: int = 0
    admin: bool = False  # holds the administrator right AND administers this cycle
    hr: bool = False
    own_unchecked: int = 0  # of `unchecked`, the report about the reader, which somebody else of HR checks
    waiting: int = 0     # a draft: people whose list of colleagues has a proposal not approved yet
    few_peers: int = 0   # a draft: reviewed people with fewer than 3 colleagues
    launching: bool = False  # a draft whose launch is running now


class Action(NamedTuple):
    code: str
    may: bool            # the reader may do it
    who: str | None      # who does it: "admin", "hr", "staff" (either); None = there is nothing to do


def stage_index(status: str, has_reports: bool = False) -> int | None:
    """The index in `STAGES`; None = cancelled, the line marks no stage."""
    if status == "draft":
        return 0
    if status == "launched":
        return 1
    if status == "closed":
        return 3 if has_reports else 2
    return 4 if status == "released" else None


def launch_blockers(*, questions: int, open_questions: int, people: int, two_managers: bool, no_forms: bool,
                    deadline: str, access: str | None = None, real_text: bool = False,
                    no_ai_key: bool = False, rules_unconfirmed: bool = False) -> tuple[str, ...]:
    """May this draft be launched, and what is missing: () = yes. The one rule for the next action, the launch page and
    the refusal. `open_questions` = questions no form would show; `access` = the code of what is open about who reads
    the reports (web/access), None = nothing."""
    found = {"questions": not questions, "open_question": bool(open_questions), "people": not people,
             "two_managers": two_managers, "no_forms": no_forms, "deadline": deadline == "none",
             "deadline_passed": deadline == "passed", "real_text": real_text, "no_ai_key": no_ai_key,
             "rules_unconfirmed": rules_unconfirmed,
             **({access: True} if access else {})}
    return tuple(code for code in DECISIONS if found.get(code))


def draft_open(f: Facts) -> list[tuple[str, int]]:
    """What a draft that may be launched still leaves open: (code, how many), the first one gets the button."""
    found = [(code, n) for code, n in (("open_lists", f.waiting), ("open_peers", f.few_peers)) if n]
    return found + ([("open_deadline", 0)] if f.deadline == "none" else [])


def next_action(f: Facts) -> Action:
    def by(code, who):
        may = f.admin if who == "admin" else f.hr if who == "hr" else f.admin or f.hr
        return Action(code, may, who)

    if f.access_closed:
        return Action("access_closed", False, None)
    if f.archived:
        return Action("archived", False, None)
    if f.status == "abandoned":
        return Action("abandoned", False, None)
    if f.cancelling and f.status in ("launched", "closed"):
        return Action("cancelling", False, None)
    if f.status == "draft":
        if f.launching:
            return Action("launching", False, None)
        for code in DECISIONS:
            if code in f.missing:
                return by(code, "admin")
        still = draft_open(f) if f.admin else []  # the lists are the administrator's business
        return by(still[0][0] if still else "launch", "admin")
    if f.status == "launched":
        if f.deadline == "passed":
            return by("close", "admin")
        if f.lists_wait:
            return by("lists", "admin")
        return by("wait" if f.deadline == "ahead" else "close_any_time", "staff" if f.deadline == "ahead" else "admin")
    if f.status == "closed":
        if not f.has_reports:
            return by("open_results", "admin")
        if f.report_check and f.unchecked:
            if f.hr and f.unchecked == f.own_unchecked:  # only the reader's own report is left to check
                if f.unopened > f.unchecked:  # the checked ones wait to be opened
                    return by("publish", "hr")
                return Action("check_other", False, None)
            return by("check", "hr")
        return by("publish" if f.unopened else "finish", "hr")
    return by("done", "staff")


def tabs(admin: bool, hr: bool, status: str) -> list[tuple[str, bool]]:
    """(tab, it opens) in their order, without the tabs this reader may not open."""
    mine = ADMIN_TABS if admin else HR_TABS if hr else ()
    return [(t, not (status == "draft" and t in AFTER_LAUNCH)) for t in mine]


def report_state(report_check: bool, ack: bool, has_row: bool, checked_at, released_at, acknowledged_at) -> str:
    """waiting | checking | checked | ready | opened | read. `has_row` = the results of this person exist. `ready` =
    a cycle without HR's check: the report is there and not open."""
    if not has_row:
        return "waiting"
    if released_at is not None:
        return "read" if ack and acknowledged_at is not None else "opened"
    if not report_check:
        return "ready"
    return "checked" if checked_at is not None else "checking"


def list_state(approves: bool, listed: int, pending: int, approved_list: bool) -> str:
    """The state of one person's list of colleagues: approved | waits | unused (the administrator picks them)."""
    if not approves:
        return "unused"
    return "approved" if approved_list or (listed and not pending) else "waits"


def forms_to_fill(rows, off=()) -> dict[str, int]:
    """reviewer (lower case) -> the forms this person fills in: given and planned ones, without the form types no question
    is asked for. A form that waits for the list to be approved is planned; a peer not approved yet is only a proposal.
    Never anything about what was sent or declined."""
    out = {}
    for r in rows:
        planned = r["approved"] or r["role"] != "peer"
        if planned and r["role"] not in off and not (r["role"] == "manager2" and "manager" in off):
            who = r["reviewer"].lower()
            out[who] = out.get(who, 0) + 1
    return out
