"""«Налаштування оцінювання»: the weights of the reviewer groups and the limits of the levels, one setting for
the installation. A `surveys_admin` sees it; changing it needs the separate right `surveys_scores` as well, so that
running cycles alone never changes how they are scored. A cycle takes the values that
hold at its launch (database trigger, migration 0130); a later change never reaches a launched cycle."""
import re
from zoneinfo import ZoneInfo

from fastapi import Depends, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import RedirectResponse

from veilback.core import scoring
from veilback.i18n import tr
from veilback.web import repo_scores
from veilback.web.screens.shell import templates
from veilback.web.security import csrf_token

SCOPE = "surveys_admin"
CHANGE_SCOPE = "surveys_scores"
PATH = "/app/system/scores"  # where the form posts
PAGE = "/app/admin/scoring"
FIELDS = ("manager", "peer", "report", "medium", "high")
BAD_WEIGHTS = "Вага має бути цілим числом від 0 до 10, і принаймні одна вага більша за 0."
BAD_LEVELS = "Межі рівнів: числа від 1 до 5, не більше двох знаків після коми, «високий» починається вище за «середній»."
_WEIGHT, _LIMIT = re.compile(r"\d{1,2}", re.ASCII), re.compile(r"[1-5]([.,]\d{1,2})?", re.ASCII)


def parse(form) -> scoring.Rules:
    """The posted values; ValueError carries the sentence for the page."""
    text = {name: str(form.get(name) or "").strip() for name in FIELDS}
    weights = [text[g] for g in scoring.COUNTED]
    if not all(_WEIGHT.fullmatch(w) and int(w) <= scoring.MAX_WEIGHT for w in weights) or not any(map(int, weights)):
        raise ValueError(tr(BAD_WEIGHTS))
    if not all(_LIMIT.fullmatch(text[name]) for name in ("medium", "high")):
        raise ValueError(tr(BAD_LEVELS))
    try:
        return scoring.Rules(*map(int, weights), *(float(text[name].replace(",", ".")) for name in ("medium", "high")))
    except ValueError:
        raise ValueError(tr(BAD_LEVELS)) from None


def context(conn, request, error=None, entered=None) -> dict:
    now = repo_scores.latest(conn)
    rules = now["rules"]
    values = {**dict(zip(FIELDS, map(str, rules.weights))), "medium": f"{rules.medium:.2f}", "high": f"{rules.high:.2f}"}
    if entered is not None:  # a refused save keeps what was typed
        values = {name: str(entered.get(name) or "")[:10] for name in FIELDS}
    return {"values": values, "by": now["by"], "at": now["at"].astimezone(ZoneInfo("Europe/Kyiv")) if now["by"] else None,
            "error": error, "saved": request.query_params.get("scores"),
            "may_change": CHANGE_SCOPE in getattr(request.state, "scopes", ())}


def register(app, repo, get_conn, signed_in_email):
    def show(request, conn, scores, status=200):
        return templates.TemplateResponse(request, "scoring_settings.html",
                                          {"scores": scores, "csrf": csrf_token(request)}, status_code=status)

    @app.get(PAGE)
    def page(request: Request, email: str = Depends(signed_in_email), conn=Depends(get_conn)):
        if SCOPE not in repo.get_scopes(conn, email):
            raise HTTPException(status_code=403, detail="not allowed")
        return show(request, conn, context(conn, request))

    @app.post(PATH)
    async def save(request: Request, email: str = Depends(signed_in_email), conn=Depends(get_conn)):
        if not {SCOPE, CHANGE_SCOPE} <= set(repo.get_scopes(conn, email)):
            raise HTTPException(status_code=403, detail="not allowed")
        form = await request.form()

        def act():
            try:
                rules = parse(form)
            except ValueError as error:
                return show(request, conn, context(conn, request, str(error), form), 400)
            saved = repo_scores.save(conn, rules, email)
            return RedirectResponse(f"{PAGE}?scores={'saved' if saved else 'same'}#scores", status_code=303)

        return await run_in_threadpool(act)
