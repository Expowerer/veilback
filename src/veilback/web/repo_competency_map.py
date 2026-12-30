"""SQL of «Назви компетенцій» (0170): which old name of a competency means which new one. Runs as `surveys_web`.
`links` is what a comparison of two cycles passes to core/cycle_compare.py."""
import psycopg

from veilback.core import competency_map

HISTORY = 100


def _audit(conn, actor, detail):
    conn.execute("INSERT INTO cycle_audit (cycle_id, action, actor, detail) VALUES (NULL, 'competency_rename', %s, %s)",
                 (actor, detail))


def links(conn) -> dict[str, str]:
    """{old key: new key} of the links in force."""
    return {r["old_key"]: r["new_key"]
            for r in conn.execute("SELECT old_key, new_key FROM competency_rename WHERE removed_at IS NULL")}


def in_force(conn) -> list[dict]:
    return conn.execute("SELECT id, old_name, old_key, new_name, new_key, created_by, created_at FROM competency_rename "
                        "WHERE removed_at IS NULL ORDER BY old_key").fetchall()


def withdrawn(conn) -> list[dict]:
    return conn.execute("SELECT id, old_name, old_key, new_name, created_by, created_at, removed_by, removed_at "
                        "FROM competency_rename WHERE removed_at IS NOT NULL ORDER BY removed_at DESC, id LIMIT %s",
                        (HISTORY,)).fetchall()


def forms(conn) -> tuple[dict[str, str], list[set[str]]]:
    """({key: name as the latest launched cycle spells it}, [the keys of each cycle's form])."""
    names, by_cycle = {}, {}
    for r in conn.execute("SELECT q.cycle_id, q.competency FROM cycle_question q JOIN cycle c ON c.id = q.cycle_id "
                          "WHERE q.competency IS NOT NULL AND c.trial_owner IS NULL ORDER BY c.launched_at DESC NULLS LAST, c.id, q.position"):
        k = competency_map.key(r["competency"])
        if k:
            names.setdefault(k, competency_map.clean(r["competency"]))
            by_cycle.setdefault(r["cycle_id"], set()).add(k)
    return names, list(by_cycle.values())


def add(conn, old: str, new: str, actor: str, restored: bool = False) -> str | None:
    """Add a link -> None, or why not (competency_map.refusal). The database has the last word on circles."""
    names, _ = forms(conn)
    old, new = competency_map.key(old), competency_map.key(new)
    try:
        with conn.transaction():
            why = competency_map.refusal(links(conn), names, old, new)
            if why:
                return why
            row = conn.execute("INSERT INTO competency_rename (old_name, old_key, new_name, new_key, created_by) "
                               "VALUES (%s, %s, %s, %s, %s) RETURNING id",
                               (names[old], old, names[new], new, actor)).fetchone()
            _audit(conn, actor, f"link {'restored' if restored else 'added'} {row['id']}")
    except psycopg.errors.UniqueViolation:
        return "taken"
    except psycopg.errors.CheckViolation:
        return "circle"
    return None


def remove(conn, link_id, actor: str) -> bool:
    """Withdraw a link. False = it is not in force (any more)."""
    with conn.transaction():
        if conn.execute("UPDATE competency_rename SET removed_by = %s, removed_at = now() "
                        "WHERE id = %s AND removed_at IS NULL", (actor, link_id)).rowcount == 0:
            return False
        _audit(conn, actor, f"link removed {link_id}")
    return True


def restore(conn, link_id, actor: str) -> str | None:
    """Put a withdrawn link back as a new row, by today's rules. None = done; 'gone' = no such withdrawn link."""
    row = conn.execute("SELECT old_key, new_key FROM competency_rename WHERE id = %s AND removed_at IS NOT NULL",
                       (link_id,)).fetchone()
    return add(conn, row["old_key"], row["new_key"], actor, restored=True) if row else "gone"


def descriptions(conn) -> dict[str, dict]:
    """{key of the name: the competency as HR keeps it (0290)}."""
    return {r["name_key"]: r for r in conn.execute(
        "SELECT id, name, name_key, description_uk, description_en, updated_by, updated_at FROM competency_info "
        "ORDER BY name_key")}


def describe(conn, item_id, name: str, description_uk: str, description_en: str, actor: str) -> str | None:
    """Add (item_id None) or change one competency of the list -> None, or why not: 'listed' | 'gone'."""
    values = (competency_map.clean(name), competency_map.key(name), description_uk, description_en, actor)
    try:
        with conn.transaction():
            if item_id is None:
                conn.execute("INSERT INTO competency_info (name, name_key, description_uk, description_en, updated_by) "
                             "VALUES (%s, %s, %s, %s, %s)", values)
            elif not conn.execute("UPDATE competency_info SET name = %s, name_key = %s, description_uk = %s, "
                                  "description_en = %s, updated_by = %s, updated_at = now() WHERE id = %s",
                                  (*values, item_id)).rowcount:
                return "gone"
    except psycopg.errors.UniqueViolation:
        return "listed"
    return None


def undescribe(conn, item_id) -> bool:
    return conn.execute("DELETE FROM competency_info WHERE id = %s", (item_id,)).rowcount > 0
