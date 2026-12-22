"""Receipt check (scorecard unit `receipt-check`; RULES T; NOT security-audited). The list of a cycle's receipts is
served whole to its participants; the comparison happens in the browser (`static/js/receipt.js`), so the server
never learns which receipt a person checks. Which cycles: `cycle_kind.step_refusal` (T7)."""
import base64
import hashlib
import pathlib
import uuid

from fastapi import Depends, HTTPException, Request
from fastapi.responses import JSONResponse

from veilback.i18n import tr
from veilback.web import repo_cycles, repo_receipt
from veilback.web.testkeys import NO_ANONYMITY
from veilback.web.screens.shell import templates
from veilback.core.cycle_kind import TEST_CYCLE_PREFIX, is_test_cycle, step_refusal  # noqa: F401  (prefix re-exported)
from veilback.core.run_mode import mode_for

RECEIPT_JS = pathlib.Path(__file__).resolve().parent.parent / "static" / "js" / "receipt.js"
templates.env.globals["receipt_js_sri"] = "sha384-" + base64.b64encode(hashlib.sha384(RECEIPT_JS.read_bytes()).digest()).decode()


def receipts_apply(test_mode: bool, cycle_name, dev_launch: bool = False) -> bool:
    """T7 for a pulse wave, which is never a real cycle: a TEST name in test mode, any name on dev (K10.1). A 360 cycle follows
    `cycle_kind.step_refusal` (the answer form and the list below)."""
    return bool(test_mode or dev_launch) and is_test_cycle(cycle_name, dev_launch)


def receipt_context(request: Request, email: str) -> dict:
    """Template context of `_receipt.html`: the reviewer hash that names the browser entries (F6), and whether the block
    carries the test label (every run mode but the real one). The block is there in every mode: a real cycle's receipts must
    stay checkable after the launch setting is switched off."""
    from veilback.web.screens.answer_form import reviewer_hash  # lazy: answer_form imports this module
    return {"receipt_rh": reviewer_hash(email), "receipt_real": getattr(request.app.state, "receipt_mode", None) == "real"}


def register(app, get_conn, signed_in_email, test_mode, cycles_repo=repo_cycles, repo=repo_receipt, dev_launch=False):
    app.state.test_mode = test_mode
    app.state.receipt_mode = mode = mode_for(test_mode, dev_launch)

    @app.get("/app/cycles/{cycle_id}/receipts")
    def receipts(cycle_id: uuid.UUID, email: str = Depends(signed_in_email), conn=Depends(get_conn)):
        """T5/T6: `{name, counted, receipts: [hex...]}`; `counted` false = not aggregated yet."""
        if not repo.is_participant(conn, email, cycle_id):  # before the admission check: an outsider learns nothing
            raise HTTPException(status_code=403, detail="not allowed")
        cycle = cycles_repo.get_cycle(conn, cycle_id)
        if cycle is None:
            raise HTTPException(status_code=404)
        if refusal := step_refusal(cycle, mode):
            raise HTTPException(status_code=409, detail=tr(refusal))  # T7
        listed = repo.list_receipts(conn, cycle_id)
        body = {"name": cycle["name"], "counted": bool(listed) or repo.has_reports(conn, cycle_id), "receipts": listed}
        if cycle.get("test_keys"):  # test keys (migration 0057): the receipt check says the cycle has no anonymity
            body["no_anonymity"] = tr(NO_ANONYMITY)
        return JSONResponse(body, headers={"Cache-Control": "no-store"})
