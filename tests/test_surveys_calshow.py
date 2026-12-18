"""CALSHOW: the calibrated value in the report (RULES V7.1, V7.2) and as the 9-box performance axis (M7). No DB."""
import decimal

from veilback.web.screens import heatmap
from test_surveys_report import FakeReports, open_report


def _with_calibration(monkeypatch, reason="Вирівнювання з командою"):
    orig = FakeReports.install

    def install(self, mp):
        self.row["calibrated"] = decimal.Decimal("3.6")
        self.row["calibration_reason"] = reason
        orig(self, mp)
    monkeypatch.setattr(FakeReports, "install", install)


def test_surveys_report_V7_1_calibrated_value_shown_to_every_viewer(monkeypatch):
    _with_calibration(monkeypatch)
    for who in ("ann@x.test", "mgr@x.test", "hr@x.test"):
        assert "Після калібрування:" in open_report(monkeypatch, who).text and ">3.6<" in open_report(monkeypatch, who).text


def test_surveys_report_V7_1_nothing_extra_when_not_calibrated(monkeypatch):
    assert "Після калібрування" not in open_report(monkeypatch, "ann@x.test").text


def test_surveys_report_V7_2_reason_only_for_hr_never_own_or_manager(monkeypatch):
    _with_calibration(monkeypatch, reason="СЕКРЕТНА-ПРИЧИНА")
    assert "СЕКРЕТНА-ПРИЧИНА" in open_report(monkeypatch, "hr@x.test").text
    assert "СЕКРЕТНА-ПРИЧИНА" not in open_report(monkeypatch, "ann@x.test").text
    assert "СЕКРЕТНА-ПРИЧИНА" not in open_report(monkeypatch, "mgr@x.test").text


def _rep(cal, avg):
    total = {"average": {"shown": avg is not None, **({"mean": avg} if avg is not None else {})}}
    return {"department": "X", "calibrated": cal, "payload": {"total": total}}


def test_surveys_heatmap_M7_calibrated_wins_else_calculated_and_under_k_is_hidden():
    reps = [_rep(decimal.Decimal("4.2"), 3.0), _rep(None, 3.6), _rep(None, 2.0), _rep(None, None)]  # 3 counted values
    assert [b["n"] for b in heatmap.performance(reps, k=1)] == [1, 1, 1]  # the hidden overall without calibration is not counted
    assert heatmap.performance([_rep(None, 4.5), _rep(None, 4.5)]) is None


def test_surveys_heatmap_P9_a_band_under_k_shows_no_count():
    reps = [_rep(None, 4.5)] * 3 + [_rep(None, 3.6)] + [_rep(None, 2.0)] * 2  # high 3, mid 1, low 2 (k = 3)
    bands = heatmap.performance(reps, k=3)
    assert [b["n"] for b in bands] == [3, None, None]
