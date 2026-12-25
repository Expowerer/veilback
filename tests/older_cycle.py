"""Cycles as they were launched before a migration. `conn` = the owner of the database (no application role can do this)."""
import contextlib


def one_step(conn, cycle_id):
    """Launched before the check step (0120): one publication for the person and the manager."""
    conn.execute("ALTER TABLE cycle DISABLE TRIGGER cycle_report_check_at_launch")
    conn.execute("UPDATE cycle SET report_check = false WHERE id = %s", (cycle_id,))
    conn.execute("ALTER TABLE cycle ENABLE TRIGGER cycle_report_check_at_launch")


@contextlib.contextmanager
def older_rules(conn):
    """Every cycle launched inside this block, by any connection and in any way, is one from before 0190: `owner_rules` is
    false already while its launch runs. Needs autocommit and no open transaction on `cycle` elsewhere."""
    if conn.execute("SELECT count(*) FROM pg_trigger WHERE tgname = 'cycle_a_owner_rules'").fetchone() in ((0,), {"count": 0}):
        yield  # a schema from before 0190: every cycle of it is one
        return
    state = conn.execute("SELECT tgenabled::text AS s FROM pg_trigger WHERE tgname = 'cycle_a_owner_rules'").fetchone()
    if (state["s"] if isinstance(state, dict) else state[0]) == "D":
        yield  # a block around this one holds it off, and ends it
        return
    conn.execute("ALTER TABLE cycle DISABLE TRIGGER cycle_a_owner_rules")
    try:
        yield
    finally:
        conn.execute("ALTER TABLE cycle ENABLE TRIGGER cycle_a_owner_rules")


def any_creator(conn):
    """The walks create cycles as `surveys_web` for actors that are nobody of the directory, which the database refuses
    since 0207. The rule itself is tested in test_surveys_owner_rules.py and test_surveys_access_rights.py."""
    if conn.execute("SELECT count(*) FROM pg_trigger WHERE tgname = 'cycle_has_creator'").fetchone()[0]:
        conn.execute("ALTER TABLE cycle DISABLE TRIGGER cycle_has_creator")


def no_access_rule(conn):
    """For walks about other preconditions of a launch: the database does not ask for the decision about access (0217)."""
    conn.execute("ALTER TABLE cycle DISABLE TRIGGER cycle_d_access_confirmed")


def before_owner_rules(conn, cycle_id):
    """The same for a cycle that is launched already. What its launch wrote by the new rules stays: prefer `older_rules`."""
    with older_rules(conn):
        conn.execute("UPDATE cycle SET owner_rules = false WHERE id = %s", (cycle_id,))


def decided(conn, cycle_id):
    """What the launch page asks for since 0191, on a draft: nobody of HR, and each person's own manager as recipient."""
    conn.execute("INSERT INTO manager_recipient_choice (cycle_id, reviewee, open_first, open_second) "
                 "SELECT cycle_id, lower(reviewee), bool_or(role = 'manager'), false FROM participant WHERE cycle_id = %s "
                 "GROUP BY cycle_id, lower(reviewee) ON CONFLICT DO NOTHING", (cycle_id,))
    conn.execute("UPDATE cycle SET access_confirmed_by = 'owner@x.test', access_confirmed_at = now() WHERE id = %s", (cycle_id,))
