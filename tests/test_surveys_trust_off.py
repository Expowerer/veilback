"""`Branding.trust_page = False`: the «Як захищена анонімність» page answers 404 and no screen links to it; and with a
host's own branding no screen names the engine. The walk needs VEILBACK_TEST_PG_ADMIN_URL (skipped without it)."""
import json
import pathlib
import re

import pytest

from older_cycle import decided
from test_surveys_fixrun import fresh_sync, person, signed_in, token
from test_surveys_testkeys import ADMIN_URL, conns, db, dbname  # noqa: F401  (module fixtures)
from test_surveys_testkeys_walk import ADMIN, ANN, HR, PEERS, seed_cycle
from test_surveys_w2hr import CID, payload, signed_in as screen_client
from test_surveys_web_shell import client, msal, repo, sign_in  # noqa: F401  (fixtures)
from veilback.core.branding import Branding
from veilback.web import repo_heatmap
from veilback.web.screens import shell

WEB = pathlib.Path(shell.__file__).resolve().parents[1]
HOST = Branding(title="Acme", logo_text="Acme", workspace="Acme 360", trust_page=False)


@pytest.fixture
def host(monkeypatch):
    monkeypatch.setitem(shell.templates.env.globals, "brand", HOST)


def test_no_screen_text_names_the_engine():
    """Every branch of every screen, also the ones a walk cannot reach (real-run notes). The trust page is the exception:
    a deployment that must not name the engine switches it off."""
    for path in (WEB / "templates").rglob("*.html"):
        if path.name != "trust.html":
            text = re.sub(r"\{#.*?#\}", "", path.read_text(encoding="utf-8"), flags=re.S)
            assert "veilback" not in text.lower(), path.name
    for path in (WEB / "locale" / "en").rglob("*.json"):
        if path.name != "trust.html.json":
            english = json.loads(path.read_text(encoding="utf-8")).values()
            assert not [t for t in english if "veilback" in t.lower()], path.name


def test_the_tab_icon_is_the_hosts_own_or_none(client, monkeypatch):  # noqa: F811
    assert 'rel="icon"' not in client.get("/app/").text
    monkeypatch.setitem(shell.templates.env.globals, "brand", Branding(icon="/app/static/overlay/img/x.svg"))
    assert '<link rel="icon" href="/app/static/overlay/img/x.svg">' in client.get("/app/").text


def test_a_switched_off_page_is_404_signed_in_or_not(client, msal, host):  # noqa: F811
    assert client.get("/app/trust").status_code == 404
    sign_in(client, msal)
    assert client.get("/app/trust").status_code == 404
    for url in ("/app/", "/app/account"):
        assert "/app/trust" not in client.get(url).text, url
    # with no anonymity page the home banner says itself what is not anonymous
    assert "Самооцінка й відповіді керівників не анонімні." in client.get("/app/").text


def test_the_cycle_summary_drops_the_pointer_sentence(monkeypatch, host):
    exec_client, _ = screen_client(monkeypatch, "exec@x.test")
    monkeypatch.setattr(repo_heatmap, "latest_cycle", lambda conn, cycle=None: {"id": CID, "name": "H2"})
    monkeypatch.setattr(repo_heatmap, "released_cycles", lambda conn: [])
    monkeypatch.setattr(repo_heatmap, "load", lambda conn, cid, *_: (
        [{"question_id": "q1", "text": "q", "competency": "c"}],
        [{"department": "Dev", "payload": payload(4.0)} for _ in range(3)]))
    text = exec_client.get("/app/heatmap?tab=sum").text
    assert "Відділів із замалими даними" in text
    assert "/app/trust" not in text and "Видані та отримані відповіді" not in text


def walk(client, seeds):
    """Every page reachable by links from the seeds, as {url: html}."""
    queue, pages, seen = list(seeds), {}, set(seeds)
    while queue:
        url = queue.pop(0)
        r = client.get(url)
        if "text/html" not in r.headers.get("content-type", ""):
            continue
        pages[url] = r.text
        for link in re.findall(r'href="(/app/[^"#]*)', r.text):
            link = link.replace("&amp;", "&")
            if link not in seen and not link.startswith(("/app/static/", "/app/logout", "/app/login")):
                seen.add(link)
                queue.append(link)
        assert len(seen) < 600
    return pages


@db
def test_no_page_of_any_role_links_to_it_or_names_the_engine(conns, dbname, host):  # noqa: F811
    admin, web, _agg = conns
    boss, holder = "boss@x.test", "holder@x.test"
    fresh_sync(admin)
    tester = ("surveys_tester",)  # dev sign-in wants any surveys_* grant; this one opens nothing
    person(admin, boss, scopes=tester)
    person(admin, ANN, manager=boss, scopes=tester)
    for email in PEERS:
        person(admin, email, scopes=tester)
    person(admin, ADMIN, scopes=("surveys_admin",))
    person(admin, HR, scopes=("surveys_hr",))
    person(admin, holder, scopes=("surveys_key_holder",))
    cid = seed_cycle(admin, "TEST walk")
    admin.execute("INSERT INTO participant (cycle_id, reviewee, reviewer, role, approved) VALUES (%s, %s, %s, 'manager', true)",
                  (cid, ANN, boss))
    draft = seed_cycle(admin, "TEST draft")
    decided(admin, cid)
    boss_admin = signed_in(web, ADMIN)
    launched = boss_admin.post(f"/app/admin/cycles/{cid}/launch", data={"csrf": token(boss_admin), "test_keys": "1"})
    assert launched.status_code == 303, launched.text

    seeds = ["/app/", "/app/account", "/app/reviews", "/app/signin", "/app/nominate", "/app/reports", "/app/team",
             "/app/heatmap", "/app/heatmap?tab=sum", "/app/results", "/app/unlock", "/app/holder/key",
             f"/app/admin/manage/{cid}", f"/app/admin/cycles/{cid}/launch", f"/app/admin/cycles/{draft}"]
    reached = {}
    for who in (PEERS[0], boss, HR, ADMIN, holder):  # participant, manager, HR, admin, key holder
        who_client = signed_in(web, who)
        assert who_client.get("/app/trust").status_code == 404, who
        pages = walk(who_client, seeds)
        for url, text in pages.items():
            assert "/app/trust" not in text, (who, url)
            # data-ns is the crypto label prefix, not a text; a host with its own namespace gets that one
            assert "veilback" not in text.replace('data-ns="veilback"', "").lower(), (who, url)
        reached[who] = pages
    for who in (PEERS[0], boss):  # the walk really opened the answer form
        assert any(u.startswith("/app/reviews/a/") for u in reached[who]), sorted(reached[who])
    assert len(reached[ADMIN]) > len(seeds)
