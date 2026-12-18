"""Pulse screens (mock pulse-builder, pulse-form, pulse-results): DEMO ONLY. The pulse feature is not built (no
table, no aggregation, no AI), so the three screens render the mock from `veilback/web/demo/pulse.py`, only when
settings.test_mode is true (elsewhere the routes do not exist and the nav hides the entries). Every block carries the
«демо-дані» chip; save, launch, submit and export are disabled. Rights: the form is for any signed-in person; the
builder and the results are for the HR admin scope (the mock's HR-admin group)."""
from fastapi import Depends, HTTPException, Request

from veilback.web.demo import pulse as demo
from veilback.web.screens.shell import templates

ADMIN_SCOPE = "surveys_admin"
PREFIX = "/app/pulse"


def register(app, repo, get_conn, signed_in_email, test_mode):
    app.state.pulse_demo = bool(test_mode)  # the nav shows the entries only then
    if not test_mode:
        return

    def admin_only(conn, email):
        if ADMIN_SCOPE not in repo.get_scopes(conn, email):
            raise HTTPException(status_code=403, detail="not allowed")

    @app.get(PREFIX)
    def pulse_form(request: Request, email: str = Depends(signed_in_email)):
        return templates.TemplateResponse(request, "pulse_form.html", {
            "d": demo, "scale": range(0, 11), "five": range(1, 6)})

    @app.get(PREFIX + "/new")
    def pulse_builder(request: Request, email: str = Depends(signed_in_email), conn=Depends(get_conn)):
        admin_only(conn, email)
        return templates.TemplateResponse(request, "pulse_builder.html", {"d": demo})

    @app.get(PREFIX + "/results")
    def pulse_results(request: Request, email: str = Depends(signed_in_email), conn=Depends(get_conn)):
        admin_only(conn, email)
        return templates.TemplateResponse(request, "pulse_results.html", {
            "d": demo, "gauge": demo.gauge(demo.ENPS["score"]), "trend": demo.trend_points(),
            "segments": [{"name": n, "n": c, "score": s, "width": None if s is None else min(100, s + 20)}
                         for n, c, s in demo.SEGMENTS]})
