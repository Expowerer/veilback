"""The frame of one cycle (`templates/_cycle_head.html`): name, status, deadline, the stage line, one next action and the
tabs. The rules are `core/cycle_stage`; this module reads the facts and holds the words.

Nothing read here moves with one person's answer: the status of the cycle, what the administrator still has to set,
lists of colleagues that wait, and after the results are opened the marks of HR."""
from datetime import datetime, timezone
from urllib.parse import parse_qsl, urlsplit

from veilback.core import cycle_stage
from veilback.core.notify import KYIV
from veilback.core.run_mode import REAL
from veilback.i18n import tr
from veilback.web import access, comment_summaries, cycle_access, holders, launch_jobs, repo_cycles, repo_nominate, repo_report, repo_rules
from veilback.web.labels import cycle_chip

ADMIN, HR = cycle_access.ADMIN, cycle_access.HR
ACCESS_ROUTE = "/app/admin/cycles/{cycle_id}/access"  # the decisions page; linked only where the deployment has it

STAGE_TITLES = {"preparation": "Підготовка", "collecting": "Збір відповідей", "opening": "Відкриття результатів",
                "check": "Перевірка HR", "open": "Звіти відкрито"}
TAB_TITLES = {"questions": "Питання", "people": "Люди", "rules": "Налаштування", "progress": "Прогрес", "reports": "Звіти"}

# code -> (title, sentence, button)
ACTIONS = {
    "questions": ("Додайте питання", "Без питань цикл не запустити.", "До питань"),
    "people": ("Додайте людей", "У циклі ще нікого немає.", "До людей"),
    "two_managers": ("Залиште по одному керівнику", "У когось два рядки «Керівник»: запуск неможливий.", "До людей"),
    "no_forms": ("Додайте форми тим, у кого їх немає",
                 "Є люди, про яких ніхто не заповнить жодної форми: запуск неможливий.", "До людей"),
    "deadline": ("Вкажіть дедлайн", "Без дедлайну цикл не запускається.", "Вказати дедлайн"),
    "open_question": ("Виправте відкрите питання, якого не побачить ніхто",
                      "Воно потребує компетенції, в якій є питання зі шкалою, та увімкненого перефразування коментарів ШІ; інакше приберіть його: його не буде в жодній формі.",
                      "До питань"),
    "deadline_passed": ("Змініть дедлайн", "Дедлайн уже минув: з таким цикл не запускається.", "Вказати дедлайн"),
    "access": ("Вирішіть, хто читає звіти", "Доступ і список HR ще не підтверджено.", "До рішень"),
    "access_cleared": ("Затвердіть вибір ще раз",
                       "Затвердження скасовано після зміни списків, керівників чи отримувачів, затвердіть ще раз.",
                       "До рішень"),
    "approver_gone": ("Затвердіть вибір ще раз", "Людини, яка затвердила вибір, уже немає в довіднику.", "До рішень"),
    "approver_same": ("Назвіть іншу людину, яка затверджує",
                      "Той, хто затверджує, не заповнює сторінку доступу й не запускає цикл.", "До рішень"),
    "undecided": ("Вирішіть, хто отримує звіти", "Не для кожної людини вирішено, хто отримає її звіт.", "До рішень"),
    "protected": ("Виправте отримувачів захищеного звіту",
                  "Захищений звіт отримує лише сама людина та її прямий керівник.", "До рішень"),
    "real_text": ("Вимкніть вільний текст", "Справжній цикл з коментарями чи відкритими питаннями поки не запускається.",
                  "До налаштувань"),
    "no_ai_key": ("Налаштуйте сервіс ШІ або вимкніть коментарі", comment_summaries.NO_KEY, "До налаштувань"),
    "rules_unconfirmed": ("Підтвердіть правила анонімності",
                          "Увімкнене правило не підтверджене: справжній цикл не запуститься.", "До правил"),
    "launch": ("Перевірте налаштування й запускайте", "Після запуску налаштування й питання заблоковано.",
               "Перейти до запуску"),
    "launching": ("Запуск триває", "Система створює ключі. Нічого робити не потрібно.", None),
    "open_lists": ("Запускати можна, але списків колег чекає на погодження: {n}", "", "Переглянути списки"),
    "open_peers": ("Запускати можна, але людей, у кого менше 3 колег: {n}", "", "До списків колег"),
    "open_deadline": ("Запускати можна, але дедлайну немає", "", "Вказати дедлайн"),
    "wait": ("Триває збір відповідей", "Дочекайтеся дедлайну. Нагадування надходять самі.", "Переглянути хід"),
    "lists": ("Погодьте списки колег", "Колеги з непогоджених списків ще не отримали форм.", "Переглянути списки"),
    "close": ("Закрийте збір", "Дедлайн минув. Закрийте цикл на вкладці «Прогрес».", "Закрити цикл"),
    "close_any_time": ("Закрийте збір, коли будете готові", "Дедлайну немає: цикл закриває адміністратор.",
                       "До закриття збору"),
    "open_results": ("Відкрийте результати", "Збір завершено. Результати відкривають тримачі ключа.",
                     "Відкрити результати"),
    "check": ("Перевірте звіти", "Неперевірений звіт не відкрити.", "До звітів на перевірці"),
    "publish": ("Відкрийте звіти", "Є звіти, які ще не відкрито.", "До відкриття звітів"),
    "finish": ("Завершіть публікацію", "Усі звіти вже відкрито по одному.", "До відкриття звітів"),
    "check_other": ("Лишився тільки ваш звіт",
                    "Його перевіряє інша людина з HR. Вам тут робити нічого.", None),
    "done": ("Дій у циклі не лишилося", "Далі розмови 1-2-1 і план розвитку.", "Переглянути звіти"),
    "archived": ("Цикл в архіві", "Його прибрано зі списку циклів. Доступ до звітів не змінено.", None),
    "access_closed": ("Доступ до звітів закрито", "Звіти закрито для всіх, доки доступ не повернуть.", None),
    "cancelling": ("Цикл скасовується", "Відповіді буде знищено непрочитаними.", None),
    "abandoned": ("Цикл скасовано", "Звітів не буде.", None),
}
WHO = {"admin": "Це робить адміністратор циклу.", "hr": "Це робить HR.",
       "staff": "Це роблять адміністратор циклу та HR."}
ALSO_OPEN = {"open_peers": "Людей, у кого менше 3 колег: {n}.", "open_deadline": "Дедлайн не вказано."}
MORE_DECISIONS = "Ще потрібні рішення: {n}."
LOCKS = "Після запуску налаштування й питання заблоковано."
TEST_KEYS_SENTENCE ="Збір завершено. Адміністратор відкриває результати однією кнопкою."


def has_access_page(app) -> bool:
    return any(getattr(r, "path", None) == ACCESS_ROUTE for r in app.routes)


def hrefs(cid) -> dict:
    base = f"/app/admin/cycles/{cid}"
    rel = f"/app/results?tab=rel&cycle={cid}"
    decisions = {c: f"{base}/access" for c in ("access", "access_cleared", "approver_gone", "approver_same", "undecided",
                                               "protected")}
    cancelled = {c: f"{base}/launch#approval" for c in ("access_cleared", "approver_gone", "approver_same")}
    return {**decisions, **cancelled, "open_question": f"{base}?step=f", "deadline_passed": f"{base}?step=s#closes_at",
            "real_text": f"{base}?step=s", "no_ai_key": f"{base}?step=s", "rules_unconfirmed": "/app/system#anonymity-rules", "questions": f"{base}?step=f", "people": f"{base}/people", "two_managers": f"{base}/people",
            "no_forms": f"{base}/people", "launch": f"{base}/launch",
            "wait": f"/app/admin/progress/{cid}", "lists": f"/app/nominate?cycle={cid}", "close": f"/app/admin/progress/{cid}#close",
            "close_any_time": f"{base}#close", "open_results": f"/app/unlock?cycle={cid}",
            "open_lists": f"/app/nominate?cycle={cid}", "open_peers": f"/app/nominate?cycle={cid}",
            "open_deadline": f"{base}?step=s#closes_at", "deadline": f"{base}?step=s#closes_at",
            "check": rel, "publish": rel, "finish": rel, "done": f"{base}/reports"}


def tab_hrefs(cid) -> dict:
    base = f"/app/admin/cycles/{cid}"
    return {"people": f"{base}/people", "questions": f"{base}?step=f", "rules": f"{base}?step=s",
            "progress": f"/app/admin/progress/{cid}", "reports": f"{base}/reports"}


def access_state(conn, cycle_id) -> str:
    """chosen (approved) | waits (something is picked, nobody approved it) | none."""
    row = conn.execute(
        """SELECT c.access_confirmed_at IS NOT NULL AS approved,
                  EXISTS (SELECT 1 FROM cycle_hr_viewer v WHERE v.cycle_id = c.id)
                  OR EXISTS (SELECT 1 FROM manager_recipient_choice m WHERE m.cycle_id = c.id) AS picked
             FROM cycle c WHERE c.id = %s""", (cycle_id,)).fetchone()
    return "chosen" if row and row["approved"] else "waits" if row and row["picked"] else "none"


def around_access(request) -> dict | None:
    """The frame of the access page, asked by `shell.html`; None = any other page, or a reader without the frame."""
    connect = getattr(request.app.state, "connect", None)
    route = getattr(request.scope.get("route"), "path", None)
    if route != ACCESS_ROUTE or connect is None:
        return None
    if not hasattr(request.state, "access_frame"):  # the page and the shell both ask: built once per request
        with connect() as conn:
            frame = build(request, conn, {"id": request.path_params["cycle_id"]}, "rules")
        request.state.access_frame = frame if frame and frame["admin"] else None
    return request.state.access_frame


def unshown_questions(conn, cycle) -> int:
    """Open questions of a draft that no role's form would show (`comment_summaries.shown_roles`)."""
    rows = repo_cycles.list_questions(conn, cycle["id"])
    cycle = {**cycle, "comments_rule": repo_rules.summaries_on(conn, cycle["id"])}
    return sum(1 for roles in comment_summaries.shown_roles(cycle, rows).values() if not roles)


def deadline_state(closes, now=None) -> str:
    return "none" if closes is None else "passed" if closes <= (now or datetime.now(timezone.utc)) else "ahead"


REAL_AI_TITLE = "Увімкніть ШІ для коментарів"


def blockers(conn, cycle, ready: dict, access_page: bool, mode=None, actor=None, now=None) -> tuple:
    """`cycle_stage.launch_blockers` from the tables. `ready` = `holders.readiness` of this cycle."""
    obstacle = access.launch_obstacle(conn, cycle["id"], actor) if access_page else None
    return cycle_stage.launch_blockers(
        questions=holders.question_count(conn, cycle["id"]), open_questions=unshown_questions(conn, cycle),
        people=ready["rows"], two_managers=bool(ready.get("two_managers")), no_forms=bool(ready.get("no_forms")),
        deadline=deadline_state(cycle.get("closes_at"), now), access=obstacle and obstacle[0],
        real_text=mode == REAL and bool(cycle.get("free_text") or cycle.get("ai_paraphrase"))
        and not (cycle.get("free_text") and cycle.get("ai_paraphrase") and repo_rules.summaries_on(conn, cycle["id"])),
        no_ai_key=comment_summaries.key_missing(conn, cycle),
        rules_unconfirmed=mode == REAL and bool(repo_rules.unconfirmed(conn)))


def draft_facts(conn, cycle, access_page: bool, mode=None, actor=None) -> dict:
    """`missing` = what still stops the launch of a draft, in the order of `cycle_stage.DECISIONS`; `waiting` and
    `few_peers` = what the launch allows and is still open (numbers only, from the lists of colleagues)."""
    ready = holders.readiness(conn, cycle["id"])
    waiting = len(ready["pending"])  # a proposal nobody has approved
    if ready["together"] and cycle.get("reviewer_mode") != "admin":
        waiting += len(ready["waiting"])  # an empty list holds the person's forms too: «Чекає» in the table
    return {"missing": blockers(conn, cycle, ready, access_page, mode, actor), "waiting": waiting,
            "few_peers": len(ready["thin"])}


def read(conn, cycle_id) -> dict | None:
    """The stored facts of a 360 cycle; None = there is no such cycle."""
    cycle = conn.execute(
        """SELECT id, name, status, kind, closes_at, reviewer_mode, peers_open, owner_rules, report_check, test_keys,
                  free_text, ai_paraphrase,
                  access_confirmed_at, archived_at, access_closed_at,
                  EXISTS (SELECT 1 FROM cycle_cancel_request r WHERE r.cycle_id = cycle.id) AS cancelling
             FROM cycle WHERE id = %s AND kind = '360'""", (cycle_id,)).fetchone()
    if cycle is None:
        return None
    cycle = dict(cycle)
    if cycle["status"] in ("closed", "released"):
        cycle["reports"] = conn.execute(
            """SELECT count(*)::integer AS n,
                      count(*) FILTER (WHERE r.checked_at IS NULL AND r.released_at IS NULL)::integer AS unchecked,
                      count(*) FILTER (WHERE r.released_at IS NULL)::integer AS unopened
                 FROM report r WHERE r.cycle_id = %s AND """ + repo_report.CYCLE_OPEN, (cycle_id,)).fetchone()
    return cycle


def facts(conn, cycle, admin: bool, hr: bool, access_page: bool, now=None, mode=None, actor=None) -> cycle_stage.Facts:
    status, closes = cycle["status"], cycle.get("closes_at")
    reports = cycle.get("reports") or {}
    return cycle_stage.Facts(
        status=status, cancelling=bool(cycle.get("cancelling")), archived=bool(cycle.get("archived_at")),
        access_closed=bool(cycle.get("access_closed_at")),
        **(draft_facts(conn, cycle, access_page, mode, actor) if conn is not None and status == "draft" else {}),
        launching=status == "draft" and launch_jobs.is_running(cycle["id"]),
        lists_wait=conn is not None and status == "launched" and bool(repo_nominate.unapproved_lists(conn, cycle["id"])),
        deadline=deadline_state(closes, now),
        own_unchecked=own_unchecked(conn, cycle["id"], actor) if conn is not None and actor and reports.get("unchecked") else 0,
        has_reports=bool(reports.get("n")), report_check=bool(cycle.get("report_check")),
        unchecked=reports.get("unchecked", 0), unopened=reports.get("unopened", 0), admin=admin, hr=hr)


def own_unchecked(conn, cycle_id, actor) -> int:
    return conn.execute("SELECT count(*)::integer AS n FROM report r WHERE r.cycle_id = %s AND r.checked_at IS NULL "
                        "AND r.released_at IS NULL AND lower(r.reviewee) = lower(%s) AND " + repo_report.OPEN_REPORT,
                        (cycle_id, actor)).fetchone()["n"]


def stage_name(index, check_off: bool = False) -> str:
    if index is None:
        return tr("Скасовано")
    code = cycle_stage.STAGES[index]
    return tr("Відкриття звітів" if check_off and code == "check" else STAGE_TITLES[code])


def check_off(cycle) -> bool:
    """A launched cycle without HR's check: its stage line promises none."""
    return cycle.get("status") not in (None, "draft") and cycle.get("report_check") is False


def next_step(cycle, f: cycle_stage.Facts) -> dict:
    """The next action in words. `href` is None for a reader who may not do it; `who` then says who does."""
    action = cycle_stage.next_action(f)
    title, sentence, button = ACTIONS[action.code]
    if action.code == "open_results" and cycle.get("test_keys"):
        sentence = TEST_KEYS_SENTENCE
    href = hrefs(cycle["id"]).get(action.code) if action.may and button else None
    title, sentence, launch = tr(title), tr(sentence) if sentence else "", None
    still = cycle_stage.draft_open(f)
    if still and action.code == still[0][0]:  # the launch is allowed: it stays as the second button
        title = title.format(n=still[0][1])
        sentence = " ".join([tr(ALSO_OPEN[code]).format(n=n) for code, n in still[1:]] + [tr(LOCKS)])
        launch = hrefs(cycle["id"])["launch"]
    elif action.code in cycle_stage.DECISIONS and len(f.missing) > 1:
        sentence = f"{sentence} {tr(MORE_DECISIONS).format(n=len(f.missing))}"
    return {"code": action.code, "title": title, "sentence": sentence, "launch": launch, "plain": False,
            "button": tr(button) if href else None, "href": href,
            "who": None if action.may or action.who is None else tr(WHO[action.who])}


def leads_here(request, cid, href: str) -> bool:
    """The button would open the page the reader is on. The cycle page itself does not count: its panes and the close
    form (`#close`) are reached by such a link."""
    to = urlsplit(href)
    if to.fragment or to.path == f"/app/admin/cycles/{cid}" or to.path != request.url.path:
        return False
    return all(request.query_params.get(k) == v for k, v in parse_qsl(to.query))


def row(request, conn, cycle) -> dict:
    """The stage and the next action of one row of the list of cycles; the rows are already only those this
    administrator may open."""
    scopes = getattr(request.state, "scopes", None) or frozenset()
    if conn is not None:
        cycle = read(conn, cycle["id"]) or cycle
    f = facts(conn, cycle, ADMIN in scopes, HR in scopes, has_access_page(request.app), **reading(request, conn))
    index = None if f.cancelling else cycle_stage.stage_index(f.status, f.has_reports)
    return {"stage": stage_name(index, check_off(cycle)), "next": next_step(cycle, f)}


def reading(request, conn) -> dict:
    """What `facts` needs to know about the deployment and the reader of this page."""
    return {"mode": getattr(request.app.state, "run_mode", None),
            "actor": None if conn is None else cycle_access.reader(request)}


def build(request, conn, cycle, tab: str | None = None) -> dict | None:
    """What `_cycle_head.html` shows to this reader, or None (no such reader of this cycle: the page keeps its own head).
    `cycle` = a row with at least id, name and status; `conn` None = only that row is known."""
    scopes = getattr(request.state, "scopes", None) or frozenset()
    if conn is None and not {"id", "name", "status"} <= set(cycle):
        return None
    if conn is not None:
        cycle = read(conn, cycle["id"])
        if cycle is None:  # a pulse wave has no such frame
            return None
    admin = ADMIN in scopes and (conn is None or cycle_access.administers(conn, cycle_access.reader(request), cycle["id"]))
    hr = HR in scopes
    if not admin and (not hr or cycle["status"] == "draft"):  # a draft is its administrators' alone (`hidden_draft`)
        return None
    f = facts(conn, cycle, admin, hr, has_access_page(request.app), **reading(request, conn))
    if not admin and tab == "rules":  # HR extends the deadline on the manage page: no «Налаштування» for this reader
        tab = "progress"
    index = cycle_stage.stage_index(f.status, f.has_reports)
    if f.cancelling:
        index = None
    links = tab_hrefs(cycle["id"])
    step = next_step(cycle, f)
    # the summaries rule is on for this draft: what is missing is the AI option, not another way round the text
    ai_off = conn is not None and "real_text" in f.missing and repo_rules.summaries_on(conn, cycle["id"])
    titles = {"real_text": REAL_AI_TITLE} if ai_off else {}
    if ai_off and step["code"] == "real_text":
        step.update(title=tr(REAL_AI_TITLE), sentence=tr(holders.REAL_NO_AI))
    if step["href"] and leads_here(request, cycle["id"], step["href"]):
        step.update(href=None, button=None)
    if step["launch"] and leads_here(request, cycle["id"], step["launch"]):  # the launch page has its own main button
        step.update(launch=None, plain=True)
    closes = cycle.get("closes_at")
    missing = [{"code": c, "title": tr(titles.get(c, ACTIONS[c][0])), "href": hrefs(cycle["id"])[c]} for c in f.missing]
    checklist, cancelled = [m for m in missing if m["code"] not in access.CODES], None
    if conn is not None and f.status == "draft" and has_access_page(request.app):  # every access line, not the first only
        checklist += access.open_items(conn, cycle["id"], cycle_access.reader(request))
        cancelled = next((access.cleared_text(conn, cycle["id"]) for m in missing if m["code"] == "access_cleared"), None)
    listed = bool(checklist) and step["code"] != "launching"  # the head then shows the checklist, with no main button
    return {"head_primary": bool(step["href"]) and not step["plain"] and not listed,
            "id": cycle["id"], "name": cycle["name"], "admin": admin,
            "chip": cycle_chip(cycle), "archived": bool(cycle.get("archived_at")),
            "deadline": tr("Дедлайн {when}", when=closes.astimezone(KYIV).strftime("%d.%m.%Y")) if closes else None,
            "stage": index,
            "stages": [{"title": stage_name(i, check_off(cycle)),
                        "state": "" if index is None else "done" if i < index else "now" if i == index else "later"}
                       for i in range(len(cycle_stage.STAGES))],
            "next": step, "missing": missing, "checklist": checklist, "cancelled": cancelled,
            "tab": tab, "tabs": [{"key": t, "title": tr(TAB_TITLES[t]), "href": links[t] if opens else None}
                                 for t, opens in cycle_stage.tabs(admin, hr, f.status)]}
