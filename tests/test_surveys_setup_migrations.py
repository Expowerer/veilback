"""Migrations 0064 (cycle type, reviewer modes) and 0065 (question roles) on a real database, and the setup SQL over it. The database tests need
VEILBACK_TEST_PG_ADMIN_URL (as in test_surveys_testkeys.py)."""
import uuid

import psycopg
import pytest

from older_cycle import decided
from veilback.core import protocol
from veilback.jobs import apply_migrations
from veilback.web import repo_cycles
from test_surveys_testkeys import ADMIN_URL, conns, db, dbname, draft  # noqa: F401  (fixtures)

LOCKED = {"manager_report_view": "full", "hr_sees_comments": True, "ai_paraphrase": True, "free_text": True,
          "reviewer_mode": "manager", "report_access_level": "full", "cycle_type": "annual",
          "peer_approver": "a@x.test"}


@db
def test_every_locked_setting_changes_in_draft_and_never_after_launch(conns):  # noqa: F811  rule: R4
    admin = conns[0]
    free, launched = draft(admin), draft(admin)
    decided(admin, launched)
    admin.execute("UPDATE cycle SET status = 'launched' WHERE id = %s", (launched,))
    for column, value in LOCKED.items():
        admin.execute(f"UPDATE cycle SET {column} = %s WHERE id = %s", (value, free))
        with pytest.raises(psycopg.errors.RaiseException, match="locked once the cycle has launched"):
            admin.execute(f"UPDATE cycle SET {column} = %s WHERE id = %s", (value, launched))


@db
def test_the_database_refuses_an_unknown_type_and_approver_mode_without_a_person(conns):  # noqa: F811
    admin = conns[0]
    cid = draft(admin)
    for sql in ("cycle_type = 'weekly'", "reviewer_mode = 'approver'", "reviewer_mode = 'approver', peer_approver = ''"):
        with pytest.raises(psycopg.errors.CheckViolation):
            admin.execute(f"UPDATE cycle SET {sql} WHERE id = %s", (cid,))


@db
def test_setup_sql_round_trip_of_type_and_approver_as_the_web_role(conns):  # noqa: F811
    admin, web, _ = conns
    cid = draft(admin)
    assert repo_cycles.save_draft(web, cid, "TEST t", "summary", False, None, [("Q?", False)],
                                  reviewer_mode="approver", cycle_type="probation", peer_approver="a@x.test")
    got = repo_cycles.get_cycle(web, cid)
    assert (got["reviewer_mode"], got["cycle_type"], got["peer_approver"]) == ("approver", "probation", "a@x.test")
    assert [c["cycle_type"] for c in repo_cycles.list_cycles(web) if c["id"] == cid] == ["probation"]


@db
def test_question_roles_are_saved_as_the_web_role_and_only_known_non_empty_sets_fit(conns):  # noqa: F811
    admin, web, _ = conns
    cid = draft(admin)
    assert repo_cycles.save_draft(web, cid, "TEST r", "summary", False, None, [("A?", False), ("B?", False)],
                                  question_roles=[["self"], ["manager", "peer", "report"]])
    assert [q["roles"] for q in repo_cycles.list_questions(web, cid)] == [["self"], ["manager", "peer", "report"]]
    for bad in ("{}", "{self,boss}", "{NULL}"):
        with pytest.raises(psycopg.errors.CheckViolation):
            admin.execute("UPDATE cycle_question SET roles = %s::text[] WHERE cycle_id = %s", (bad, cid))


def _apply(conn, files):
    for f in files:
        with conn.transaction():
            conn.execute("SELECT set_config('surveys.protocol_namespace', %s, true)", (protocol.namespace(),))
            conn.execute(f.read_text(encoding="utf-8"))


@db
def test_the_upgrade_leaves_a_released_cycle_as_it_was():
    name = "up_" + uuid.uuid4().hex[:8]
    files = sorted((f for f in apply_migrations.MIGRATIONS.iterdir() if f.name.endswith(".sql")), key=lambda f: f.name)
    with psycopg.connect(ADMIN_URL, autocommit=True) as c:
        c.execute(f'CREATE DATABASE "{name}"')
    try:
        with psycopg.connect(psycopg.conninfo.make_conninfo(ADMIN_URL, dbname=name), autocommit=True) as admin:
            _apply(admin, [f for f in files if f.name < "0064"])
            cid = draft(admin)
            with admin.transaction():
                admin.execute("SET LOCAL session_replication_role = replica")
                admin.execute("UPDATE cycle SET status = 'released' WHERE id = %s", (cid,))
            snapshot = "SELECT to_jsonb(c) FROM cycle c"
            question = "SELECT to_jsonb(q) FROM cycle_question q"
            old_cycle, old_question = admin.execute(snapshot).fetchone()[0], admin.execute(question).fetchone()[0]
            _apply(admin, [f for f in files if f.name >= "0064"])
            assert admin.execute(snapshot).fetchone()[0] == {**old_cycle, "cycle_type": None, "peer_approver": None,
                                                             "share_announced": False,  # 0079: not told about sharing
                                                             "peers_open": False,  # 0083
                                                             "intro": "", "archived_at": None,  # 0089
                                                             "reminder_days": [2, 1],  # 0092: the schedule it had
                                                             "access_closed_at": None, "access_closed_by": None,  # 0270
                                                             "access_closed_reason": None,
                                                             "created_at": None,  # 0271: nothing tells when it was made
                                                             "hr_meeting_link": True,  # 0312: an older cycle keeps HR's link
                                                             "late_approver": None,  # 0260
                                                             "reminder_middle": False, "reminder_after": False,  # 0140
                                                             "reminder_admins": False,
                                                             "self_cannot_rate": True,  # 0141: the option stays
                                                             "report_blocks": None,  # 0100: every block
                                                             "recipients_fixed": False,  # 0104: the old access rule
                                                             "assistant_access": False,  # 0106: closed to assistants
                                                             "report_check": False, "ack_enabled": True,  # 0120: one publication
                                                             "score_rules": None,  # 0130: the older formula
                                                             "tips_in_report": False, "low_reminder": False,  # 0295: off
                                                             "low_reminder_days": 7,  # 0320: the week it had
                                                             "owner_rules": False,  # 0190: the rules it was launched with
                                                             "summaries_for_hr": False,  # 0210
                                                             "forms_together": True, 
                                                             "low_letter": True, "extended_from": None, "extended_at": None,
                                                             "access_confirmed_by": None, "access_confirmed_at": None,
                                                             "access_confirmed_person": None, "access_confirmed_actor": None,
                                                             "created_by": None,  # 0207: not recorded before
                                                             "trial_owner": None, "trial_started": None,  # 0231: not a trial
                                                             "team_report": False, "team_intro": None,  # 0315
                                                             "originals_until": None}  # 0333: keeps no originals
            assert admin.execute(question).fetchone()[0] == {
                **old_question, "roles": ["self", "manager", "peer", "report"], "scored": True,  # 0065, 0075
                "competency": None, "required": False,  # 0093
                **dict.fromkeys(("title", "note", "text_self", "text_manager", "text_report"))}
    finally:
        with psycopg.connect(ADMIN_URL, autocommit=True) as c:
            c.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')
