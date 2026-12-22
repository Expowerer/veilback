"""Pulse respondent screen (slice 1). A signed-in person sees only their OWN open waves and whether their ballot was taken
(P21); no one else's state, no list of people (P14). The builder, launch, results and CSV live in `pulse_admin.py`.

NOT built yet: the ballot itself. Pulse needs role `pulse` in `core/blind_ballot` (ballot_info, parse_ballot_message,
keyset_code) and in the relay's role check; those are `core/` changes outside this lane, so the page shows the questions
read-only and says so. Roster membership and the one issuance row (`repo_pulse.claim_issuance`) are already in place."""
from fastapi import Depends, Request

from veilback.web import repo_pulse
from veilback.web.screens.shell import templates

PREFIX = "/app/pulse"


def register(app, repo, get_conn, signed_in_email, test_mode, pulse=repo_pulse):
    app.state.pulse_demo = bool(test_mode)  # shell nav and cycle_setup read this as the test-mode flag: keep it

    @app.get(PREFIX)
    def pulse_form(request: Request, email: str = Depends(signed_in_email), conn=Depends(get_conn)):
        waves = pulse.my_waves(conn, email)
        questions = {w["cycle_id"]: pulse.wave_questions(conn, w["cycle_id"]) for w in waves}
        return templates.TemplateResponse(request, "pulse_form.html", {
            "waves": waves, "questions": questions, "texts": pulse.QUESTION_TEXT, "scale": range(0, 11), "five": range(1, 6)})
