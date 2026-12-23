"""Small texts of the results screens and the form: not anonymous (self, only manager), foreign account, legend, thresholds."""
import pytest

from test_surveys_answer_form import client, review, setting  # noqa: F401  (fixtures)
from veilback.web.screens import answer_form, heatmap
from veilback.web.screens.shell import templates


def page(client, setting, monkeypatch, role, managers):  # noqa: F811
    setting["review"] = dict(review(), role=role, manager_count=managers)
    monkeypatch.setattr(answer_form, "list_assignments", lambda conn, email: [
        {"cycle_id": setting["review"]["cycle_id"], "reviewee": "bob@x.test", "role": role}])
    url = f"/app/reviews/a/{answer_form.assignment_handle(setting['review']['cycle_id'], role, 'bob@x.test')}"
    return client.get(url).text


@pytest.mark.parametrize("role, managers, named", [("self", 1, True), ("manager", 1, True), ("manager", 2, False),
                                                   ("peer", 1, False)])
def test_self_and_an_only_manager_are_told_the_answer_is_not_anonymous(client, setting, monkeypatch, role, managers, named):  # noqa: F811
    html = page(client, setting, monkeypatch, role, managers)
    assert ("Ця відповідь не анонімна." in html) is named
    assert ("Надіслати анонімно</button>" in html) is not named


def test_the_printed_thresholds_and_legend_match_the_rules():
    assert [heatmap.result_band(v) for v in (4.0, 3.9, 3.5, 3.4)] == ["high", "mid", "mid", "low"]
    assert [heatmap.heat_class(v) for v in (3.3, 3.4, 3.6, 3.7, 3.8, 3.9, 4.2, 4.3)] == [
        "h1", "h2", "h2", "h3", "h3", "h4", "h4", "h5"]
    source = templates.env.loader.get_source(templates.env, "heatmap.html")[0]
    assert 'id="legend"' in source and "високий від 4,0; середній від 3,5 до 4,0; низький нижче 3,5" in source
