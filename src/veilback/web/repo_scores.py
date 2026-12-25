"""SQL of the score rules (migration 0130): the setting of the installation and the copy a cycle keeps from its launch.
Runs as `surveys_web`, which can read the setting and add a new version of it, never change or delete one."""
from veilback.core import scoring


def latest(conn) -> dict:
    """{rules, by, at}: the values the next launch takes, and who set them (None = still the ones of the upgrade)."""
    row = conn.execute(
        """SELECT r.weight_manager, r.weight_peer, r.weight_report, r.level_medium, r.level_high, r.set_at,
                  COALESCE((SELECT d.display_name FROM directory d WHERE lower(d.work_email) = lower(r.set_by)
                             ORDER BY d.work_email LIMIT 1), r.set_by) AS set_by
             FROM score_rule r ORDER BY r.id DESC LIMIT 1""").fetchone()
    return {"rules": scoring.Rules(row["weight_manager"], row["weight_peer"], row["weight_report"],
                                   float(row["level_medium"]), float(row["level_high"])),
            "by": row["set_by"], "at": row["set_at"]}


def save(conn, rules: scoring.Rules, actor: str) -> bool:
    """False = nothing differs from the values in force, nothing written."""
    with conn.transaction():
        if latest(conn)["rules"] == rules:
            return False
        conn.execute("INSERT INTO score_rule (weight_manager, weight_peer, weight_report, level_medium, level_high, set_by) "
                     "VALUES (%s, %s, %s, %s, %s, %s)", (*rules.weights, str(rules.medium), str(rules.high), actor))
    return True


def for_launch(conn, cycle_id) -> scoring.Rules | None:
    """What the launch page shows: a draft gets the values in force, a launched cycle its own (None = older formula)."""
    row = conn.execute("SELECT status, score_rules FROM cycle WHERE id = %s", (cycle_id,)).fetchone()
    if row is None:
        return None
    return latest(conn)["rules"] if row["status"] == "draft" else scoring.rules_of(row["score_rules"])
