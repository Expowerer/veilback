"""SQL of the recommendation library (0160). Runs as `surveys_web`. Texts and conditions only: nothing here reads a cycle's
people, answers or reports. The database keeps the rules (a change makes a draft, the history is written by a trigger)."""
import psycopg

FIELDS = ("competency", "score_from", "score_to", "person_role", "low_group", "text_uk", "text_en")
COLUMNS = "id, " + ", ".join(FIELDS) + ", state, version, changed_by, changed_at, approved_by, approved_at"
# step -> (from which states, to which)
STEPS = {"approve": (("draft",), "approved"), "take_back": (("approved",), "draft"),
         "retire": (("draft", "approved"), "retired"), "restore": (("retired",), "draft")}


def listing(conn) -> list[dict]:
    return conn.execute("SELECT " + COLUMNS + " FROM recommendation "
                        "ORDER BY lower(competency), score_from, score_to, person_role, low_group, id").fetchall()


def approved(conn) -> list[dict]:
    """What core/tip_library.suggest picks from."""
    return conn.execute("SELECT " + COLUMNS + " FROM recommendation WHERE state = 'approved'").fetchall()


def get(conn, item_id) -> dict | None:
    return conn.execute("SELECT " + COLUMNS + " FROM recommendation WHERE id = %s", (item_id,)).fetchone()


def history(conn, item_id) -> list[dict]:
    return conn.execute("SELECT version, action, actor, at FROM recommendation_history WHERE recommendation_id = %s "
                        "ORDER BY id DESC", (item_id,)).fetchall()


def form_competencies(conn) -> list[str]:
    """The competency names used in the forms of 360 cycles that are neither cancelled nor archived."""
    return [r["competency"] for r in conn.execute(
        "SELECT DISTINCT q.competency FROM cycle_question q JOIN cycle c ON c.id = q.cycle_id WHERE c.kind = '360' AND c.trial_owner IS NULL "
        "AND c.status <> 'abandoned' AND c.archived_at IS NULL AND btrim(q.competency) <> '' ORDER BY 1").fetchall()]


def create(conn, values: dict, actor: str) -> str | None:
    """A new draft -> its id, or None when the same text for the same conditions is already there."""
    row = conn.execute(
        "INSERT INTO recommendation (" + ", ".join(FIELDS) + ", created_by, changed_by) VALUES ("
        + ", ".join(f"%({f})s" for f in FIELDS) + ", %(actor)s, %(actor)s) ON CONFLICT DO NOTHING RETURNING id",
        {**values, "actor": actor}).fetchone()
    return str(row["id"]) if row else None


def _refused(conn, item_id) -> str:
    return "gone" if get(conn, item_id) is None else "moved"


def save(conn, item_id, version: int, values: dict, actor: str) -> str:
    """New words or conditions of the version the person had on screen; an approved text becomes a draft. Nothing
    differs = nothing happens (an approval stays). 'ok' | 'taken' | 'moved' (changed or retired meanwhile) | 'gone'."""
    now = get(conn, item_id)
    if now is None:
        return "gone"
    if now["version"] != version or now["state"] == "retired":
        return "moved"
    if all((float(now[f]) if f.startswith("score") else now[f]) == values[f] for f in FIELDS):
        return "ok"
    try:
        done = conn.execute(
            "UPDATE recommendation SET " + ", ".join(f"{f} = %({f})s" for f in FIELDS) + ", state = 'draft', "
            "changed_by = %(actor)s WHERE id = %(id)s AND version = %(version)s AND state <> 'retired'",
            {**values, "actor": actor, "id": item_id, "version": version}).rowcount
    except psycopg.errors.UniqueViolation:
        return "taken"
    return "ok" if done else _refused(conn, item_id)


def step(conn, item_id, version: int, name: str, actor: str) -> str:
    """One of STEPS for the version the person had on screen. A repeated click is 'ok' and writes nothing.
    'ok' | 'taken' (the same text was added again after this one was retired) | 'moved' | 'gone'."""
    before, after = STEPS[name]
    try:
        done = conn.execute("UPDATE recommendation SET state = %s, changed_by = %s "
                            "WHERE id = %s AND version = %s AND state = ANY(%s)",
                            (after, actor, item_id, version, list(before))).rowcount
    except psycopg.errors.UniqueViolation:
        return "taken"
    if done:
        return "ok"
    now = get(conn, item_id)
    return "ok" if now and now["version"] == version and now["state"] == after else "moved" if now else "gone"


def materials(conn) -> list[dict]:
    """The library of materials with links (0290)."""
    return conn.execute("SELECT id, title, url, competency, competency_key, updated_by, updated_at "
                        "FROM library_material ORDER BY competency_key, lower(title), id").fetchall()


def keep_material(conn, item_id, title: str, url: str, competency: str, competency_key: str, actor: str) -> bool:
    """Add (item_id None) or change one material. False = the one to change is not there."""
    values = (title, url, competency, competency_key, actor)
    if item_id is None:
        conn.execute("INSERT INTO library_material (title, url, competency, competency_key, updated_by) "
                     "VALUES (%s, %s, %s, %s, %s)", values)
        return True
    return conn.execute("UPDATE library_material SET title = %s, url = %s, competency = %s, competency_key = %s, "
                        "updated_by = %s, updated_at = now() WHERE id = %s", (*values, item_id)).rowcount > 0


def remove_material(conn, item_id) -> bool:
    return conn.execute("DELETE FROM library_material WHERE id = %s", (item_id,)).rowcount > 0
