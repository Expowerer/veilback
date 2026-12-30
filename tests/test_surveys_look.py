"""Look of the screens: tab order, one word and one colour per status, the main button, short hints. The first tests
are pure; the last one needs VEILBACK_TEST_PG_ADMIN_URL."""
import pathlib
import re

import pytest

from older_cycle import decided
from test_surveys_cycle_manage import client, cycle
from test_surveys_testkeys import conns, db, dbname  # noqa: F401  (fixtures)
from veilback.core import cycle_stage
from veilback.web import cycle_frame, labels

WEB = pathlib.Path(labels.__file__).resolve().parent
CSS = (WEB / "static" / "css" / "surveys.css").read_text(encoding="utf-8")
STATES = [{"status": "draft"}, {"status": "draft", "peers_open": True}, {"status": "launched"}, {"status": "closed"},
          {"status": "released"}, {"status": "abandoned"}, {"status": "closed", "cancelling": True}]


def variables(block: str) -> dict:
    found = re.search(re.escape(block) + r"\{(.*?)\n\}", CSS, re.S).group(1)
    return dict(re.findall(r"(--[\w-]+):\s*(#[0-9A-Fa-f]{3,6})", found))


LIGHT = variables(":root")
THEMES = [LIGHT, {**LIGHT, **variables("[data-theme=dark]")}]


def contrast(one: str, two: str) -> float:
    def light(colour):
        h = colour.lstrip("#")
        h = "".join(c * 2 for c in h) if len(h) == 3 else h
        parts = [int(h[i:i + 2], 16) / 255 for i in (0, 2, 4)]
        r, g, b = [c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4 for c in parts]
        return 0.2126 * r + 0.7152 * g + 0.0722 * b
    high, low = sorted((light(one), light(two)), reverse=True)
    return (high + 0.05) / (low + 0.05)


def test_the_tabs_go_questions_people_settings_progress_reports():
    titles = [cycle_frame.TAB_TITLES[t] for t, _ in cycle_stage.tabs(True, True, "launched")]
    assert titles == ["Питання", "Люди", "Налаштування", "Прогрес", "Звіти"]


def test_every_status_has_its_own_words_and_its_own_readable_colour():
    chips = [labels.cycle_chip(c) for c in STATES]
    assert len({cls for cls, _ in chips}) == len({words for _, words in chips}) == len(STATES)
    assert "Триває збір" in [words for _, words in chips]
    for cls, _ in chips:
        assert f".chip.{cls}{{background:var(--{cls}-bg);color:var(--{cls}-ink)" in CSS
        for theme in THEMES:
            assert contrast(theme[f"--{cls}-bg"], theme[f"--{cls}-ink"]) >= 4.5, cls


def test_the_main_button_takes_one_branding_colour_that_reads_in_both_themes():
    assert LIGHT["--primary"] == "#0620BC"
    assert ".btn.primary{background:var(--primary);" in CSS
    for theme in THEMES:
        for background in ("--primary", "--primary-hover"):
            assert contrast(theme[background], theme["--primary-ink"]) >= 4.5
    written = [p.name for p in WEB.rglob("*") if p.suffix in (".css", ".html", ".js", ".py") and "vendor" not in p.parts
               and "0620bc" in p.read_text(encoding="utf-8").lower()]
    assert written == ["surveys.css"]


@pytest.mark.parametrize("template", ["edit.html", "_reminders.html", "_summary_settings.html"])
def test_a_hint_does_not_repeat_that_the_launch_locks_the_settings(template):
    """The page says it once, above its buttons."""
    source = (WEB / "templates" / "cycle_setup" / template).read_text(encoding="utf-8")
    assert "Після запуску не змінюється.</" not in source and "За замовчуванням вимкнено" not in source


def mains(html: str) -> list[str]:
    return re.findall(r'class="btn[^"]*\bprimary\b[^"]*"[^>]*>([^<]*)<', html)


def frame_of(page: str) -> str:
    return page.split('id="cycle-head">', 1)[1].split("</header>", 1)[0]


def pane(page: str, name: str) -> str:
    return page.split(f'<div data-pane="{name}"', 1)[1].split("<div data-pane=", 1)[0]


@db
def test_a_setup_screen_has_one_main_button(conns, dbname):  # noqa: F811
    cid, _ = cycle(conns[0])
    c = client(dbname)
    page = c.get(f"/app/admin/cycles/{cid}").text  # items are open: the frame shows the checklist, «Зберегти» leads
    assert 'id="checklist-link"' in page
    head = frame_of(page)
    assert mains(head) == []
    assert mains(pane(page, "s")) == ["Зберегти"] and mains(pane(page, "f")) == ["Зберегти"]
    access = c.get(f"/app/admin/cycles/{cid}/access").text
    assert mains(access) == ["Зберегти"]
    conns[0].execute("UPDATE cycle SET closes_at = now() + interval '30 days' WHERE id = %s", (cid,))
    decided(conns[0], cid)  # nothing stops the launch: the frame's next step is the main one, and only it
    page = c.get(f"/app/admin/cycles/{cid}").text
    assert len(mains(frame_of(page))) == 1
    assert mains(pane(page, "s")) == [] and mains(pane(page, "f")) == []
    assert len(mains(c.get(f"/app/admin/cycles/{cid}/access").text)) == 1
