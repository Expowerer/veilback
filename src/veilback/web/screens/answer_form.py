"""Answer-form screen (RULES F1-F5): my reviews -> form -> submitted, plus the static files the form's JS needs.

The server only renders the questions and serves the public keys; all crypto (blind, encrypt) runs in the
browser (`static/js/answer_form.js`). CSP: no inline script. The one inline element is the import map that
`@hpke/core` needs for `@hpke/common` (an external import map is not supported by any browser); it is
allowed by its SHA-256 in `script-src` for the form page only, so no `unsafe-inline` anywhere (W5)."""
import base64
import hashlib
import hmac
import json
import mimetypes
import pathlib
import uuid
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from fastapi import Depends, HTTPException, Request
from fastapi.responses import RedirectResponse

from veilback.web.settings import share_links_on
from veilback.web import comment_summaries, repo_access, repo_cycles, repo_scores, repo_web
from veilback.i18n import tr
from veilback.web.labels import Translated
from veilback.web.testkeys import NO_ANONYMITY
from veilback.web.security import CSP, csrf_token
from veilback.core.blind_ballot import ROLES, keyset_code
from veilback.core.cycle_kind import step_refusal
from veilback.core.run_mode import mode_for

STATIC = pathlib.Path(__file__).resolve().parent.parent / "static"
FORM_PREFIX = "/app/reviews"
ROLE_TITLES = Translated({
    "self": "Самооцінка", "manager": "Оцінка підлеглого", "manager2": "Оцінка підлеглого (другий керівник)", "peer": "Оцінка колеги",
    "report": "Оцінка керівника",
})
SCALE = ("Зовсім не погоджуюсь", "Скоріше не погоджуюсь", "Нейтрально", "Скоріше погоджуюсь", "Повністю погоджуюсь")
K_MIN = 3
_handle_secret: bytes = b""  # set by register(); keys the opaque form handles (N4)


# --- SQL (runs as surveys_web; every predicate is scoped by the signed-in email; needs migration 0008's
# cycle_question.text / has_comment). Replaced by fakes in the unit tests.
def list_reviews(conn, email):
    return conn.execute(
        """SELECT c.id AS cycle_id, c.name AS cycle_name, c.closes_at, c.owner_rules, c.trial_owner IS NOT NULL AS trial, p.reviewee, p.role, p.done, p.declined,
                  form_cancelled(p.cycle_id, p.reviewee, p.reviewer, p.role) AS cancelled,
                  COALESCE(d.display_name, p.reviewee) AS reviewee_name
             FROM participant p JOIN cycle c ON c.id = p.cycle_id
             LEFT JOIN directory d ON lower(d.work_email) = lower(p.reviewee)
            WHERE c.status = 'launched' AND p.approved AND lower(p.reviewer) = lower(%s)
            ORDER BY c.name, p.role, p.reviewee""", (email,)).fetchall()


def list_assignments(conn, email):
    """The own approved rows of launched or closed cycles (what get_review can open), to resolve a form handle."""
    return conn.execute(
        """SELECT p.cycle_id, p.reviewee, p.role
             FROM participant p JOIN cycle c ON c.id = p.cycle_id
            WHERE c.status IN ('launched', 'closed') AND p.approved AND lower(p.reviewer) = lower(%s)""",
        (email,)).fetchall()


def get_review(conn, email, cycle_id, reviewee, role):
    """One own assignment of a launched or closed cycle (F8: a closed one shows "can no longer be sent") with the
    cycle's locked R2/R3 settings and planned close time, or None."""
    return conn.execute(
        """SELECT c.id AS cycle_id, c.name AS cycle_name, p.reviewee, p.role, p.done, p.declined,
                  form_cancelled(p.cycle_id, p.reviewee, p.reviewer, p.role) AS cancelled,
                  rule_on(c.id, 'form_changes') AS form_changes,
                  EXISTS (SELECT 1 FROM issuance i WHERE i.cycle_id = p.cycle_id AND lower(i.reviewer) = lower(p.reviewer)
                           AND lower(i.reviewee) = lower(p.reviewee) AND i.role = p.role) AS issued,
                  COALESCE(d.display_name, p.reviewee) AS reviewee_name,
                  c.manager_report_view, c.hr_sees_comments, c.free_text, c.status AS cycle_status, c.closes_at, c.test_keys, c.trial_owner IS NOT NULL AS trial,
                  c.report_access_level, c.share_announced, c.real_run, c.intro, c.ai_paraphrase, c.owner_rules, c.summaries_for_hr,
                  (rule_on(c.id, 'hr_full_report') AND rule_on(c.id, 'comments_summary')) AS hr_full_report, rule_on(c.id, 'files_within_rights') AS files_within_rights,
                  rule_on(c.id, 'comments_summary') AS comments_rule,
                  (SELECT n.kept_until FROM comment_notice(c.id) n) AS originals_until,
                  (SELECT count(*) FROM participant m WHERE m.cycle_id = p.cycle_id AND m.reviewee = p.reviewee
                                    AND m.role = 'manager')::integer AS manager_count,  -- 1 = shown alone (A3)
                  (SELECT count(*) FROM participant m WHERE m.cycle_id = p.cycle_id AND lower(m.reviewee) = lower(p.reviewee)
                                    AND m.role = p.role AND m.approved)::integer AS group_size, c.self_cannot_rate,
                  rule_on(c.id, 'small_groups') AS small_groups,
                  EXISTS (SELECT 1 FROM participant m WHERE m.cycle_id = p.cycle_id AND m.reviewee = p.reviewee
                           AND m.role = 'manager2') AS second, c.recipients_fixed,  -- 0104: who signs, who opens
                  EXISTS (SELECT 1 FROM report_recipient x WHERE x.cycle_id = p.cycle_id
                           AND x.reviewee = lower(p.reviewee) AND x.role = 'manager') AS opens_first,
                  EXISTS (SELECT 1 FROM report_recipient x WHERE x.cycle_id = p.cycle_id
                           AND x.reviewee = lower(p.reviewee) AND x.role = 'manager2') AS opens_second,
                  (SELECT count(*) FROM ballot_reissue b WHERE (b.cycle_id, b.reviewer, b.reviewee, b.role)
                                    = (p.cycle_id, p.reviewer, p.reviewee, p.role))::integer AS issue_gen  -- L5 generation
             FROM participant p JOIN cycle c ON c.id = p.cycle_id
             LEFT JOIN directory d ON lower(d.work_email) = lower(p.reviewee)
            WHERE c.status IN ('launched', 'closed') AND p.approved AND p.cycle_id = %s
              AND lower(p.reviewer) = lower(%s) AND lower(p.reviewee) = lower(%s) AND p.role = %s""",
        (cycle_id, email, reviewee, role)).fetchone()


def launcher(conn, email, cycle_id) -> str | None:
    """The name of the person who launched the cycle, for somebody who answers in it; None = not a participant, or the
    person is not in the directory any more."""
    row = conn.execute(
        """SELECT d.display_name FROM cycle_audit a JOIN directory d ON lower(d.work_email) = lower(a.actor)
            WHERE a.cycle_id = %s AND a.action = 'launch' AND EXISTS (SELECT 1 FROM participant p
                  WHERE p.cycle_id = a.cycle_id AND p.approved AND lower(p.reviewer) = lower(%s))
            ORDER BY a.id LIMIT 1""", (cycle_id, email)).fetchone()
    return row["display_name"] if row else None


def get_questions(conn, cycle_id, role):
    """Only the questions put to this role: filtered on the server, the others never reach the page."""
    return repo_cycles.get_questions(conn, cycle_id, role)


def get_hpke_key(conn, cycle_id, email):
    """F1: the cycle's answer-encryption key, only for a person who takes part in the launched cycle."""
    return conn.execute(
        """SELECT k.hpke_public_key, k.hpke_fingerprint FROM cycle_key k JOIN cycle c ON c.id = k.cycle_id
            WHERE k.cycle_id = %s AND c.status = 'launched'
              AND EXISTS (SELECT 1 FROM participant p WHERE p.cycle_id = k.cycle_id
                           AND (lower(p.reviewer) = lower(%s) OR lower(p.reviewee) = lower(%s)))""",
        (cycle_id, email, email)).fetchone()


# --- pure helpers
KEEP_DAYS = 180  # how long a browser that never comes back keeps the encrypted copy of an answer


def keep_until(closes_at, owner_rules) -> str:
    """The date the browser gets for its kept copy and draft (answer_form.js, shell.js). With the new rules the copy stays
    until the cycle is closed, so that an answer can be changed after an extension: the date is then only the limit for a
    browser that is never used again, renewed on every visit."""
    if owner_rules:
        return (datetime.now(timezone.utc) + timedelta(days=KEEP_DAYS)).isoformat()
    return closes_at.isoformat() if closes_at else ""


def past_deadline(review) -> bool:
    """The new rules only: the common deadline has passed, nothing is accepted until it is extended."""
    return bool(review.get("owner_rules") and review["closes_at"] is not None
                and review["closes_at"] <= datetime.now(timezone.utc))


def before_deadline(review) -> bool:
    """Running and the planned close time not passed: until then a form can be declined. Taking it back needs only a
    running cycle."""
    return review["cycle_status"] == "launched" and (
        review["closes_at"] is None or review["closes_at"] > datetime.now(timezone.utc))


def can_decline(review) -> bool:
    """Not the self review, nothing sent and no permission ever issued (the database checks the same, 0094). With the new
    rules a manager does not decline (0196)."""
    if review.get("owner_rules") and review["role"] in ("manager", "manager2"):
        return False
    return (review["role"] != "self" and not review["done"] and not review.get("declined") and not review.get("cancelled") and not review.get("issued")
            and not review.get("issue_gen") and before_deadline(review))


LEVEL_TEXTS = {  # cycle.report_access_level: what a respondent reads before answering, beside who reads the report
    "view": "Керівник і HR бачитимуть оцінки без коментарів.",
    "full": "Звіт можна завантажити й надрукувати.",
}

PASS_ON = {  # cycle.share_announced (migration 0079): what the respondent is told about passing the report on
    True: "Працівник і керівник можуть показати звіт іншій людині: лише оцінки, без коментарів.",
    False: "Передати звіт іншій людині не можна.",
}


def level_text(level, share_announced, share_links=False, readers_follow=False) -> str:
    """`readers_follow` = the sentence of `r4_readers` follows and alone names who reads. An unknown level narrows."""
    if level not in ("share", "full"):
        return "" if readers_follow else tr(LEVEL_TEXTS["view"])
    said = [tr(LEVEL_TEXTS["full"])] if level == "full" else []
    if share_links:
        said.append(tr(PASS_ON[bool(share_announced)]))
    return " ".join(said)


def scoring_rules(conn, cycle_id, owner_rules):
    """What a reviewer is told about the counting before they answer: only in a cycle under the rules of 0190."""
    return repo_scores.for_launch(conn, cycle_id) if owner_rules else None


def auto_closes(review, mode) -> bool:
    """Migration 0076: the job closes a test cycle at its planned time; else an admin closes it by hand. With the new
    rules (0197) always by hand."""
    return (mode != "real" and not review["real_run"] and not review.get("owner_rules") and review["closes_at"] is not None
            and review["closes_at"] > datetime.now(timezone.utc))


def r4_texts(manager_report_view, hr_sees_comments, level="share") -> dict:
    """F5/R4: what the manager and HR will see, from the cycle's locked settings. The access level only narrows them
    (`report.access`); an unknown value narrows."""
    if level not in ("share", "full"):
        manager_report_view, hr_sees_comments = "summary", False
    return {
        "manager": tr("повну версію звіту") if manager_report_view == "full" else tr("скорочену версію звіту (підсумок)"),
        "hr": tr("звіти разом із коментарями") if hr_sees_comments else tr("звіти без коментарів"),
    }


def r4_undecided() -> dict:
    """The preview of a draft in which nobody has chosen a reader yet."""
    return {"readers": tr("Результат побачать: людина, про яку ця форма; хто ще, ще не вирішено.")}


def r4_readers(people=None, hr_full=False) -> dict:
    """With the rules of 0190: who will read the result. `people` = repo_access.readers for the person of this form; None
    (the preview of a draft) = the general sentence."""
    opens = tr("Людина, про яку ця форма, може на обмежений час відкрити свій звіт одному фахівцю HR або своєму керівникові.")  # 0300
    if hr_full:  # 0330: said before anybody writes
        opens += " " + tr("Фахівець HR, якому вона відкриє звіт, побачить увесь звіт, разом з узагальненнями коментарів.")
    if people is None:
        return {"opens": opens, "readers": tr("Звіт побачать: людина, яку ви оцінюєте, люди, яких для неї призначили, і призначені HR (HR — лише загальну оцінку й оцінки компетенцій).")}
    who = [tr(text) for on, text in ((people["manager"], "прямий керівник"), (people["manager2"], "другий керівник")) if on]
    if people["named"]:
        who.append(tr("ще названі люди: {n}", n=people["named"]))
    hr = tr("HR зі списку бачить лише загальну оцінку й оцінки компетенцій, а звітів про захищених людей не бачить") if people["hr"] else tr("HR оцінок не бачить")
    if not who:
        return {"opens": opens, "readers": tr("Звіт отримає лише людина, про яку ця форма; {hr}.", hr=hr)}
    return {"opens": opens, "readers": tr("Звіт отримають: людина, про яку ця форма, {who}; {hr}.", who=", ".join(who), hr=hr)}


def r4_for(conn, review, level) -> dict:
    if review.get("owner_rules"):
        said = r4_readers(repo_access.readers(conn, review["cycle_id"], review["reviewee"]), review.get("hr_full_report"))
        return {**said, "opens": ""} if review.get("trial") else said  # a trial report cannot be opened to anybody
    return r4_texts(review["manager_report_view"], review["hr_sees_comments"], level)


def cycle_codes(conn, email, cycle_ids, list_keys=None) -> dict:
    """TEST MODE ONLY (the caller checks): cycle id -> the F2 launch code, computed from the cycle's public keys, so
    the tester's links carry `#k=<code>` and nothing is pasted. A cycle without the full key set has no entry."""
    list_keys = list_keys or repo_web.list_cycle_keys
    out = {}
    for cid in {str(c): c for c in cycle_ids}.values():
        keys = {r["role"]: bytes(r["sign_public_key"]) for r in list_keys(conn, cid, email)}
        hpke = get_hpke_key(conn, cid, email) if set(ROLES) <= set(keys) else None  # no full key set: no code, no 2nd query
        if hpke is not None:
            out[str(cid)] = keyset_code(keys, bytes(hpke["hpke_public_key"]))
    return out


def link_code_cycle_ids(cycle_ids, names, test_mode=False, dev_launch=False) -> list:
    """F2: which of the open cycles get `#k=` in the app's own links. Test mode: all of them. Dev flag
    (`dev_test_launch`): all of them too (K10.1: on dev every cycle is a test cycle). Otherwise none: a
    real cycle's code never comes from the server. `names` maps str(cycle id) -> cycle name."""
    return list(cycle_ids) if (test_mode or dev_launch) else []  # `names` kept for the callers; the name no longer matters


def assignment_handle(cycle_id, role, reviewee) -> str:
    """N4: the opaque per-assignment handle in the form URL (HMAC of cycle | role | reviewee under a server secret), so
    the web access log never names the reviewee. Surveys-web resolves it against the signed-in person's own rows."""
    if not _handle_secret:
        raise RuntimeError("form handle secret is not set")
    msg = "\x00".join(("sv-form-v1", str(cycle_id), role, reviewee.lower())).encode()
    return hmac.new(_handle_secret, msg, hashlib.sha256).hexdigest()[:32]


def resolve_handle(rows, handle):
    """The own row (cycle_id, reviewee, role) whose handle matches, or None."""
    for r in rows:
        if hmac.compare_digest(assignment_handle(r["cycle_id"], r["role"], r["reviewee"]), handle):
            return r
    return None


def form_href(cycle_id, role, reviewee, codes=None) -> str:
    """The form link (handle, not the reviewee); with `codes` (test mode) it carries the cycle's code in the
    fragment, which the server never sees."""
    code = (codes or {}).get(str(cycle_id))
    return f"{FORM_PREFIX}/a/{assignment_handle(cycle_id, role, reviewee)}" + (f"#k={code}" if code else "")


def reviewer_hash(email: str) -> str:
    """F6: names the browser-storage entries of this signed-in reviewer (another person on the same browser
    profile has another hash)."""
    return hashlib.sha256(email.strip().lower().encode()).hexdigest()[:32]


def closes_label(closes_at) -> str | None:
    """F8: the planned close time for the page, Kyiv time (UTC if the tz database is missing), or None."""
    if closes_at is None:
        return None
    try:
        return tr("{when} (Київ)", when=closes_at.astimezone(ZoneInfo("Europe/Kyiv")).strftime("%d.%m.%Y %H:%M"))
    except ZoneInfoNotFoundError:
        return closes_at.astimezone(timezone.utc).strftime("%d.%m.%Y %H:%M UTC")


def _sri(data: bytes) -> str:
    return "sha384-" + base64.b64encode(hashlib.sha384(data).digest()).decode()


def import_map(manifest: dict, form_js_sri: str) -> str:
    """The import map text: `@hpke/common` -> the vendored file, plus an `integrity` entry for every vendored
    .js file and the form script (browsers that support it check them on every module load, F3/W5)."""
    base = "/app/static/vendor/"
    integrity = {f"{base}{lib['dir']}/{f['path']}": f["sri_sha384"]
                 for lib in manifest["libs"] for f in lib["files"] if f["path"].endswith(".js")}
    integrity["/app/static/js/answer_form.js"] = form_js_sri
    return json.dumps({"imports": {"@hpke/common": f"{base}hpke-common-1.13.0/esm/mod.js"},
                       "integrity": integrity}, sort_keys=True, separators=(",", ":"))


def page_csp(importmap: str | None = None) -> str:
    """The global CSP plus our own fonts and, for the form page only, the hash of its import map.
    No `unsafe-inline`."""
    script = "script-src 'self'"
    if importmap is not None:
        h = base64.b64encode(hashlib.sha256(importmap.encode()).digest()).decode()
        script += f" 'sha256-{h}'"
    return CSP.replace("script-src 'self'", script)


def register(app, get_conn, signed_in_email, templates, test_mode: bool = False, secret: str = "",
             dev_launch: bool = False) -> None:
    global _handle_secret
    _handle_secret = hashlib.sha256(b"sv-form-handle|" + secret.encode()).digest() if secret else b""
    for ext, mime in ((".js", "text/javascript"), (".mjs", "text/javascript"), (".css", "text/css")):
        mimetypes.add_type(mime, ext)  # Windows registry can say text/plain; module scripts need JS

    manifest = json.loads((STATIC / "vendor" / "MANIFEST.json").read_text(encoding="utf-8"))
    form_js_sri = _sri((STATIC / "js" / "answer_form.js").read_bytes())
    importmap = import_map(manifest, form_js_sri)
    mode = mode_for(test_mode, dev_launch)

    # added after csp_middleware, so it is the outer one and has the last word on these pages
    @app.middleware("http")
    async def form_csp(request, call_next):
        response = await call_next(request)
        if request.url.path.startswith(FORM_PREFIX):
            on_form = getattr(request.state, "af_form", False)
            response.headers["Content-Security-Policy"] = page_csp(importmap if on_form else None)
        elif request.url.path != "/app/":  # the shell's pages use the self-hosted Roboto too (the landing keeps the
            # a page that carries its own import map (the unlock page) sets request.state.importmap
            response.headers["Content-Security-Policy"] = page_csp(getattr(request.state, "importmap", None))  # bare CSP pinned by test_w5; it falls back)
        return response

    def render(request, name, **ctx):
        return templates.TemplateResponse(request, f"answer_form/{name}", {"csrf": csrf_token(request), **ctx})

    @app.get(FORM_PREFIX)
    def my_reviews(request: Request, email: str = Depends(signed_in_email), conn=Depends(get_conn)):
        viewing = getattr(request.state, "view_as", None)  # «view as» shows a declined form like an unanswered one
        reviews = [{**r, "declined": bool(r.get("declined")) and not viewing} for r in list_reviews(conn, email)]
        ids = link_code_cycle_ids([r["cycle_id"] for r in reviews if not r["done"] and not r.get("cancelled")],
                                  {str(r["cycle_id"]): r["cycle_name"] for r in reviews}, test_mode, dev_launch)
        ids = list(ids) + [r["cycle_id"] for r in reviews if r.get("trial") and not r["done"] and r["cycle_id"] not in ids]
        request.state.trial = any(r.get("trial") for r in reviews)
        codes = cycle_codes(conn, email, ids) if ids else None
        reviews = [{**r, "past": past_deadline(r), "href": form_href(r["cycle_id"], r["role"], r["reviewee"], codes)}
                   for r in reviews]
        return render(request, "reviews.html", email=email, reviews=reviews, role_titles=ROLE_TITLES,
                      rhash=reviewer_hash(email))

    @app.get(f"{FORM_PREFIX}/submitted")
    def submitted(request: Request, c: str = "", email: str = Depends(signed_in_email), conn=Depends(get_conn)):
        try:
            name = launcher(conn, email, uuid.UUID(c)) if c else None
        except ValueError:
            name = None
        request.state.trial = any(r.get("trial") and str(r["cycle_id"]) == c for r in list_reviews(conn, email))  # 0231
        return render(request, "submitted.html", email=email, launcher=name)

    @app.get(FORM_PREFIX + "/{cycle_id}/hpke-key")
    def hpke_key(cycle_id: uuid.UUID, email: str = Depends(signed_in_email), conn=Depends(get_conn)):
        """F1: the answer key and its fingerprint (the role keys come from GET /app/cycles/{id}/keys)."""
        row = get_hpke_key(conn, cycle_id, email)
        if row is None:
            raise HTTPException(status_code=403, detail="not allowed")
        return {"public_key": base64.b64encode(bytes(row["hpke_public_key"])).decode(),
                "fingerprint": row["hpke_fingerprint"]}

    def own_review(conn, email, handle):
        row = resolve_handle(list_assignments(conn, email), handle)
        review = None if row is None else get_review(conn, email, row["cycle_id"], row["reviewee"], row["role"])
        if review is None:
            raise HTTPException(status_code=404)
        return row, review

    def decline_page(request, email, handle, review, state, status=200):
        """state: 'ask' (confirm), 'declined' (take it back) or 'refused'."""
        response = render(request, "decline.html", email=email, review=review, state=state,
                          title=ROLE_TITLES[review["role"]], action=f"{FORM_PREFIX}/a/{handle}",
                          open=review["cycle_status"] == "launched" and not past_deadline(review))
        response.status_code = status
        return response

    @app.get(FORM_PREFIX + "/a/{handle}/decline")
    def decline_ask(handle: str, request: Request, email: str = Depends(signed_in_email), conn=Depends(get_conn)):
        if getattr(request.state, "view_as", None):  # «view as» never learns whether a form was declined
            raise HTTPException(status_code=404)
        _, review = own_review(conn, email, handle)
        return decline_page(request, email, handle, review, "ask" if can_decline(review) else "refused")

    @app.post(FORM_PREFIX + "/a/{handle}/decline")
    def decline(handle: str, request: Request, email: str = Depends(signed_in_email), conn=Depends(get_conn)):
        row, review = own_review(conn, email, handle)
        if review.get("cancelled") or not repo_web.set_declined(conn, row["cycle_id"], email, row["reviewee"], row["role"], True):
            return decline_page(request, email, handle, review, "refused", 409)
        return RedirectResponse(FORM_PREFIX, status_code=303)

    @app.post(FORM_PREFIX + "/a/{handle}/take-back")
    def take_back(handle: str, request: Request, email: str = Depends(signed_in_email), conn=Depends(get_conn)):
        row, review = own_review(conn, email, handle)
        if review.get("cancelled") or not repo_web.set_declined(conn, row["cycle_id"], email, row["reviewee"], row["role"], False):
            return decline_page(request, email, handle, review, "refused", 409)
        return RedirectResponse(f"{FORM_PREFIX}/a/{handle}", status_code=303)

    @app.get(FORM_PREFIX + "/a/{handle}")
    def form(handle: str, request: Request, email: str = Depends(signed_in_email), conn=Depends(get_conn)):
        row, review = own_review(conn, email, handle)
        cycle_id, role = row["cycle_id"], row["role"]
        viewing = getattr(request.state, "view_as", None)
        if review.get("cancelled") and not review["done"]:  # no form, no script: one sentence, whatever was begun
            return render(request, "cancelled.html", email=email, review=review)
        if review.get("declined") and not review["done"] and not viewing:  # no form and no script until taken back
            return decline_page(request, email, handle, review, "declined")
        level = review.get("report_access_level") or "share"
        request.state.trial = bool(review.get("trial"))
        request.state.af_form = True  # this page carries the import map: its hash goes into the CSP
        rows = list_reviews(conn, email)
        open_rows = [f"{r['cycle_id']}:{r['role']}:{r['reviewee']}" for r in rows if not r["done"]]
        sent_rows = [f"{r['cycle_id']}:{r['role']}:{r['reviewee']}" for r in rows if r["done"]]  # a kept copy stays
        deadlines = {str(r["cycle_id"]): keep_until(r["closes_at"], r.get("owner_rules")) for r in rows if r.get("closes_at")}
        past = review["cycle_status"] == "launched" and past_deadline(review)
        questions, summaries = comment_summaries.form_questions(review, role, get_questions(conn, cycle_id, role))
        return render(request, "form.html", email=email, summaries=summaries, review=review, title=ROLE_TITLES[role], deadlines=deadlines,
                      closed=review["cycle_status"] != "launched" or past, past=past,
                      closes=closes_label(review["closes_at"]),
                      until=keep_until(review["closes_at"], review.get("owner_rules")),
                      decline_href=f"{FORM_PREFIX}/a/{handle}/decline" if can_decline(review) and not viewing else None,
                      auto_close=auto_closes(review, mode), draft=not viewing,  # no draft under "view as"
                      rhash=reviewer_hash(email), open_rows=open_rows, sent_rows=sent_rows,
                      must_choose=role == "self" and not review.get("self_cannot_rate", True),
                      receipt=step_refusal({"name": review["cycle_name"], "real_run": review["real_run"]}, mode) is None,  # T7
                      questions=questions, scale=[tr(x) for x in SCALE], k_min=K_MIN, importmap=importmap,
                      form_js_sri=form_js_sri, r4=r4_for(conn, review, level),
                      level_text=level_text(level, review.get("share_announced", True), share_links_on(request),
                                            bool(review.get("owner_rules"))),
                      score_rules=scoring_rules(conn, cycle_id, review.get("owner_rules")),
                      no_anonymity=tr(NO_ANONYMITY) if review.get("test_keys") else None)  # test keys (migration 0057)
