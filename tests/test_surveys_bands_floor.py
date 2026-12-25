"""The 9-box bands and cells of a cycle under the rules of 0190: 4 people, and the department map's rule about the
people unknown to the reader. No DB."""
from veilback.web.screens import heatmap


def reps(*bands):
    """(value, known) x count -> released reports."""
    return [{"reviewee": f"p{value}{known}{i}", "calibrated": value, "payload": {}, "known": known}
            for value, known, n in bands for i in range(n)]


def counts(rows):
    out = heatmap.performance(rows, 4, by_reader=True)
    return None if out is None else [band["n"] for band in out]


def test_no_band_tells_about_one_to_three_people_the_reader_does_not_know():
    assert counts(reps((4.5, False, 5), (3.7, False, 6), (3.0, False, 7))) == [5, 6, 7]
    assert counts(reps((4.5, True, 9), (3.7, True, 6), (3.0, False, 3))) is None  # 3 unknown in all: nothing
    assert counts(reps((4.5, False, 3), (3.7, False, 6), (3.0, False, 7))) == [None, None, 7]  # under 4
    # 8 in the band, 2 of them unknown: the count would tell where those two are
    assert counts(reps((4.5, True, 6), (4.5, False, 2), (3.7, False, 6), (3.0, False, 7))) == [None, None, 7]
    # one band alone holds too few unknown people and another is large: never only one hidden
    out = counts(reps((4.5, True, 9), (4.5, False, 1), (3.7, False, 4), (3.0, False, 5)))
    assert out.count(None) >= 2 and out[0] is None
    assert counts(reps((4.5, True, 4), (3.7, True, 5), (3.0, True, 6))) == [4, 5, 6]  # all known: nothing to learn


def test_the_cells_of_the_grid_follow_the_same_rule():
    rows = [{**r, "name": r["reviewee"], "potential": "low" if i < 5 else "high"}
            for i, r in enumerate(reps((4.5, False, 7)))]
    perf = heatmap.performance(rows, 4, by_reader=True)
    top = heatmap.ninebox(rows, False, perf, 4, known=set())[0]
    assert [c["n"] for c in top] == [None, None, None]  # 5 and 2: hiding the 2 alone would give it away
