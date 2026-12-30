"""'Як захищена анонімність' (scorecard unit `anonymity-page`): a static explanation page for every signed-in person.
The text states only what is built (RULES A, B, F2, G, H, J, K1, U); the one live part is the published counts of the
latest closed cycle (`published_counts`, J5; readable by `surveys_web`). Counts are totals, never per person."""
import base64
import hashlib
from pathlib import Path

from fastapi import Depends, HTTPException, Request

from veilback.i18n import tr
from veilback.web import testkeys
from veilback.web.screens.shell import templates, trust_page_on


HOLDER_JS = ("holder_key.js", "service_pin.js", "unlock.js", "holder_code.js")  # K16: the pages whose code a holder must trust (K6)


FORM_JS = ("answer_form.js", "signin_ballot.js", "receipt.js", "announce_code.js")  # the form scripts the in-browser check hashes
JS_DIR = Path(__file__).resolve().parent.parent / "static" / "js"
FINGERPRINT_JS_SRI = "sha384-" + base64.b64encode(hashlib.sha384((JS_DIR / "trust_fingerprint.js").read_bytes()).digest()).decode()


def holder_js_hashes(js_dir=None, names=HOLDER_JS) -> list[tuple[str, str]]:
    """K16: (file name, full SHA-256 hex) of the holder-page scripts exactly as this server serves them, so a second
    person can compare with `sha256sum` of the same files in the release they reviewed."""
    js_dir = js_dir or JS_DIR
    return [(name, hashlib.sha256((js_dir / name).read_bytes()).hexdigest()) for name in names]


def latest_counts(conn):
    """Counts of the most recent cycle that is closed, released or abandoned (the job fills them at J5), or None.
    C4: an abandoned cycle names its reason (`abandon_reason`)."""
    return conn.execute(
        """SELECT c.name AS cycle_name, p.issued, p.received, p.rejected, p.destroyed, p.abandon_reason
             FROM cycle c JOIN published_counts p ON p.cycle_id = c.id
            WHERE c.status IN ('closed', 'released', 'abandoned') AND c.trial_owner IS NULL
              AND NOT (c.real_run AND p.abandon_reason IS NOT DISTINCT FROM 'cancelled')  -- 0350: nothing is counted
              AND NOT (c.real_run AND EXISTS (SELECT 1 FROM cycle_cancel_request q  -- also before the job ran
                                               WHERE q.cycle_id = c.id))
            ORDER BY c.launched_at DESC NULLS LAST, c.id LIMIT 1""").fetchone()


def comment_rules(conn) -> dict:
    """Which of the comment rules this page has to speak of: a switch is on now, or a cycle was launched with it."""
    if conn is None:
        return {}
    row = conn.execute(
        """SELECT EXISTS (SELECT 1 FROM rule_switch WHERE code = 'comments_summary' AND is_on)
                  OR EXISTS (SELECT 1 FROM cycle_rule WHERE code = 'comments_summary' AND is_on) AS summary,
                  EXISTS (SELECT 1 FROM rule_switch WHERE code = 'comments_compare' AND is_on)
                  OR EXISTS (SELECT 1 FROM cycle WHERE originals_until IS NOT NULL AND status <> 'draft') AS compare,
                  EXISTS (SELECT 1 FROM rule_switch WHERE code = 'small_groups' AND is_on)
                  OR EXISTS (SELECT 1 FROM cycle_rule WHERE code = 'small_groups' AND is_on) AS small""").fetchone()
    return dict(row) if row and "summary" in row else {}


def small_group_cycles(conn, email) -> list[str]:
    """The names of the reader's own launched cycles with the switch `small_groups`."""
    return [r["name"] for r in conn.execute(
        """SELECT c.name FROM cycle c WHERE c.status <> 'draft' AND rule_on(c.id, 'small_groups')
              AND EXISTS (SELECT 1 FROM participant p WHERE p.cycle_id = c.id
                          AND (lower(p.reviewer) = lower(%s) OR lower(p.reviewee) = lower(%s)))
            ORDER BY c.launched_at DESC NULLS LAST, c.name""", (email, email)).fetchall()]


def register(app, get_conn, signed_in_email):
    js_hashes = holder_js_hashes()  # fixed files of this image: read once
    form_hashes = holder_js_hashes(names=FORM_JS)

    def switched_on():  # before the sign-in check: a switched-off page is 404 for everybody
        if not trust_page_on():
            raise HTTPException(status_code=404)

    @app.get("/app/trust", dependencies=[Depends(switched_on)])
    def trust_page(request: Request, email: str = Depends(signed_in_email), conn=Depends(get_conn)):
        return templates.TemplateResponse(request, "trust.html", {"counts": latest_counts(conn), "comment_rules": comment_rules(conn),
            "small_cycles": [] if conn is None else small_group_cycles(conn, email), "js_hashes": js_hashes,
            "form_hashes": form_hashes, "fingerprint_js_sri": FINGERPRINT_JS_SRI, "test_keys_note": tr(testkeys.TRUST_NOTE)})
