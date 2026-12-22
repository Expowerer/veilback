"""0.1.5: the places where the lanes meet (question roles from setup to the form, the export link on the report page)."""
from test_surveys_report_export import signed_in
from test_surveys_testkeys import conns, db, dbname, draft  # noqa: F401  (fixtures)

from veilback.web import repo_cycles
from veilback.web.screens import answer_form


@db
def test_the_form_gets_only_the_questions_setup_gave_to_the_role(conns):  # noqa: F811
    admin, web, _ = conns
    cid = draft(admin)
    assert repo_cycles.save_draft(web, cid, "TEST r", "summary", False, None,
                                  [("All?", False), ("Self?", False), ("Boss?", False)],
                                  question_roles=[["self", "manager", "peer", "report"], ["self"], ["manager"]])
    asked = {role: [q["text"] for q in answer_form.get_questions(web, cid, role)]
             for role in ("self", "manager", "peer", "report")}
    assert asked == {"self": ["All?", "Self?"], "manager": ["All?", "Boss?"], "peer": ["All?"], "report": ["All?"]}
    assert len(repo_cycles.get_questions(web, cid)) == 3


def test_the_export_link_shows_only_to_those_the_export_admits(monkeypatch):
    for level, linked in (("view", False), ("share", False), ("full", True)):
        client, url, _, _ = signed_in(monkeypatch, "mgr@x.test", view="full", level=level)
        assert ('id="export-csv"' in client.get(url).text) is linked
        assert (client.get(url + "/export.csv").status_code == 200) is linked
