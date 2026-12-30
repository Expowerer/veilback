"""«Адміністратори циклу» (0207): who administers one cycle. The owner (its creator) adds and removes others among the
people who already hold the administrator right; when no owner holds it any more, HR does. A cycle with nobody (or one
made before the creator was recorded) is taken over by an administrator here. The database decides every write; a
refused reader gets the answer of a cycle that does not exist."""
import uuid

from fastapi import Depends, Form, HTTPException, Request
from fastapi.responses import RedirectResponse

from veilback.i18n import tr
from veilback.web import cycle_access, cycle_frame
from veilback.web.security import csrf_token
from veilback.web.screens.shell import templates

PATH = "/app/admin/cycles/{cycle_id}/administrators"
REFUSALS = {"no_right": "У цієї людини немає права адміністратора циклів.",
            "already": "Ця людина вже адмініструє цикл.",
            "last": "Принаймні один адміністратор з чинним правом має лишитися."}


def register(app, repo, get_conn, signed_in_email):
    def standing(conn, email, cycle_id):
        """What this reader is to the cycle; 404 when nothing."""
        cycle = conn.execute("SELECT id, name, kind, cycle_without_administrator(id) AS orphan, "
                             "may_manage_cycle_admins(%s, id) AS manage, administers(%s, id) AS mine, "
                             "NOT EXISTS (SELECT 1 FROM cycle_admin a WHERE a.cycle_id = cycle.id) AS unrecorded "
                             "FROM cycle WHERE id = %s", (email, email, cycle_id)).fetchone()
        right = cycle_access.PULSE if cycle and cycle["kind"] == "pulse" else cycle_access.ADMIN
        admin = right in repo.get_scopes(conn, email)
        if cycle is None or not (cycle["mine"] or cycle["manage"] or (admin and cycle["orphan"])):
            raise HTTPException(status_code=404)
        return dict(cycle, take=admin and (cycle["orphan"] or cycle["unrecorded"]))

    def page(request, conn, email, cycle_id, status_code=200, error=None):
        cycle = standing(conn, email, cycle_id)
        people, candidates = [], []
        if cycle["mine"] or cycle["manage"]:  # to anybody else: the name of the cycle and nothing more
            people = conn.execute(
                "SELECT a.person_key, a.owner, coalesce(d.display_name, '') AS name, d.work_email AS email, "
                "cycle_admin_right(a.person_key) AS holds FROM cycle_admin a "
                "LEFT JOIN directory d ON d.person_key = a.person_key WHERE a.cycle_id = %s "
                "ORDER BY a.owner DESC, 3, a.person_key", (cycle_id,)).fetchall()
        if cycle["manage"]:
            listed = {p["person_key"] for p in people}
            candidates = [r for r in conn.execute(
                "SELECT DISTINCT d.person_key, d.display_name AS name, d.work_email AS email FROM directory_grant g "
                "JOIN directory d ON d.person_key = g.person_key WHERE cycle_right(d.person_key, %s) ORDER BY 2, 3",
                (cycle_id,)).fetchall()
                if r["person_key"] not in listed]
        return templates.TemplateResponse(request, "cycle_admins.html", {
            "csrf": csrf_token(request), "frame": cycle_frame.build(request, conn, cycle, "rules"), "cycle": cycle, "people": people, "candidates": candidates,
            "error": error, "done": request.query_params.get("done")}, status_code=status_code)

    def write(request, conn, email, cycle_id, sql, params):
        standing(conn, email, cycle_id)
        code = conn.execute(sql, params).fetchone()["r"]
        if code == "not_allowed" or code == "not_found":
            raise HTTPException(status_code=404)
        if code != "ok":
            return page(request, conn, email, cycle_id, 409, tr(REFUSALS[code]))
        here = PATH.format(cycle_id=cycle_id)
        # who removed themselves no longer reaches the page
        left = not conn.execute("SELECT administers(%s, %s) OR may_manage_cycle_admins(%s, %s) AS r",
                                (email, cycle_id, email, cycle_id)).fetchone()["r"]
        return RedirectResponse("/app/admin/cycles" if left else here + "?done=1", status_code=303)

    @app.get(PATH)
    def show(cycle_id: uuid.UUID, request: Request, email: str = Depends(signed_in_email), conn=Depends(get_conn)):
        return page(request, conn, email, cycle_id)

    @app.post(PATH + "/add")
    def add(cycle_id: uuid.UUID, request: Request, person: str = Form(""), email: str = Depends(signed_in_email),
            conn=Depends(get_conn)):
        return write(request, conn, email, cycle_id, "SELECT add_cycle_admin(%s, %s, %s) AS r", (cycle_id, email, person))

    @app.post(PATH + "/remove")
    def remove(cycle_id: uuid.UUID, request: Request, person: str = Form(""), email: str = Depends(signed_in_email),
               conn=Depends(get_conn)):
        return write(request, conn, email, cycle_id, "SELECT remove_cycle_admin(%s, %s, %s) AS r", (cycle_id, email, person))

    @app.post(PATH + "/take")
    def take(cycle_id: uuid.UUID, request: Request, email: str = Depends(signed_in_email), conn=Depends(get_conn)):
        return write(request, conn, email, cycle_id, "SELECT take_over_cycle(%s, %s) AS r", (cycle_id, email))
