"""SQL of «Групи» (0103): named lists of people to copy into draft cycles. Runs as `surveys_web`. Members are kept by
person_key. The audit says who did what with which group and how many people, never who the people are."""
import psycopg

NAME_MAX = 200


def _audit(conn, actor, detail):
    conn.execute("INSERT INTO cycle_audit (cycle_id, action, actor, detail) VALUES (NULL, 'person_group', %s, %s)",
                 (actor, detail[:200]))


def listing(conn) -> list[dict]:
    """Every group with its members: [{id, name, members: [{key, name}]}], by name."""
    groups = {r["id"]: {"id": str(r["id"]), "name": r["name"], "members": []}
              for r in conn.execute("SELECT id, name FROM person_group ORDER BY name").fetchall()}
    for r in conn.execute("SELECT group_id, person_key, name FROM person_group_member ORDER BY name, person_key"):
        if r["group_id"] in groups:
            groups[r["group_id"]]["members"].append({"key": r["person_key"], "name": r["name"]})
    return list(groups.values())


def create(conn, name: str, actor: str) -> str | None:
    """A new empty group -> its id, or None when the name is taken."""
    with conn.transaction():
        row = conn.execute("INSERT INTO person_group (name, created_by) VALUES (%s, %s) ON CONFLICT (name) DO NOTHING "
                           "RETURNING id", (name, actor)).fetchone()
        if row is None:
            return None
        _audit(conn, actor, f"group created {row['id']}")
    return str(row["id"])


def save(conn, group_id, name: str, keys, actor: str) -> str:
    """Rename and replace the members. A key is taken if it is in the directory now (with today's name) or is already a
    member (a person who left stays until removed here). 'ok' | 'taken' | 'gone'."""
    try:
        with conn.transaction():
            if conn.execute("UPDATE person_group SET name = %s WHERE id = %s", (name, group_id)).rowcount == 0:
                return "gone"
            names = {r["person_key"]: r["name"] for r in conn.execute(
                "SELECT person_key, name FROM person_group_member WHERE group_id = %s", (group_id,)).fetchall()}
            names.update((r["person_key"], r["display_name"]) for r in conn.execute(
                "SELECT person_key, display_name FROM directory WHERE person_key = ANY(%s)", (list(keys),)).fetchall())
            conn.execute("DELETE FROM person_group_member WHERE group_id = %s", (group_id,))
            members = [(group_id, k, names[k]) for k in dict.fromkeys(keys) if k in names]
            with conn.cursor() as cur:
                cur.executemany("INSERT INTO person_group_member (group_id, person_key, name) VALUES (%s, %s, %s)",
                                members)
            _audit(conn, actor, f"group changed {group_id} ({len(members)} people)")
    except psycopg.errors.UniqueViolation:
        return "taken"
    return "ok"


def delete(conn, group_id, actor: str) -> bool:
    with conn.transaction():
        if conn.execute("DELETE FROM person_group WHERE id = %s", (group_id,)).rowcount == 0:
            return False
        _audit(conn, actor, f"group deleted {group_id}")
    return True


def audit_use(conn, cycle_id, actor: str, group_id: str, added: int, already: int, gone: int):
    conn.execute("INSERT INTO cycle_audit (cycle_id, action, actor, detail) VALUES (%s, 'participants', %s, %s)",
                 (cycle_id, actor, f"group added {group_id}: {added} added, {already} already, {gone} not in directory"))
