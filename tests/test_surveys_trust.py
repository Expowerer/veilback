"""Trust page ('Як захищена анонімність'): visible to every signed-in person, linked from the shell nav and the landing
banner, counts come from the published counts only, and the text does not claim what is not built."""
import pytest

from veilback.web.screens import trust
from veilback.web.screens.shell import nav_groups
from test_surveys_web_shell import client, msal, repo, sign_in  # noqa: F401  (fixtures)


def test_trust_needs_sign_in(client):
    assert client.get("/app/trust").status_code == 401


def test_trust_page_for_a_person_with_no_scopes_and_counts_are_the_published_ones(client, msal, monkeypatch):
    monkeypatch.setattr(trust, "latest_counts",
                        lambda conn: {"cycle_name": "H2 2026", "issued": 412, "received": 389, "rejected": 1, "destroyed": 388})
    sign_in(client, msal)
    r = client.get("/app/trust")
    assert r.status_code == 200 and "Як захищена анонімність" in r.text
    assert "<b>412</b>" in r.text and "<b>389</b>" in r.text and "<b>388</b>" in r.text and "H2 2026" in r.text
    assert "<b>1</b>відхилено" in r.text  # HOW_IT_WORKS lists rejected
    assert "жодна окрема людина" not in r.text and "лише агрегати" not in r.text  # no absolute promise
    assert "5 років" in r.text and "90 днів" in r.text  # engine retention defaults stated
    for fact in ("14 днів", "Head of HR", "CEO", "Teams"):  # deployment facts belong to branding/trust_extra.html
        assert fact not in r.text
    assert 'href="/app/trust"' in r.text  # the shell nav entry, current page


def test_trust_page_without_a_closed_cycle_shows_no_numbers(client, msal, monkeypatch):
    monkeypatch.setattr(trust, "latest_counts", lambda conn: None)
    sign_in(client, msal)
    assert "Закритих циклів ще немає" in client.get("/app/trust").text


def test_trust_page_does_not_claim_unbuilt_features(client, msal, monkeypatch):
    monkeypatch.setattr(trust, "latest_counts", lambda conn: None)
    sign_in(client, msal)
    text = client.get("/app/trust").text
    assert "k ≥ 4" not in text and "9f2c" not in text  # mock's segment threshold and invented code hash
    assert "POC" not in text and "tools/verify_form.py" in text  # the check of the form code is built: say how to run it
    assert "на момент запуску" in text and "не зовнішній аудит" in text  # and what it does not prove
    assert "disabled" not in text and "data-fp-run" in text  # the fingerprint button is real, not a disabled stub


def test_fingerprint_display_lists_form_scripts_with_the_published_hash_and_states_the_limit(client, msal, monkeypatch):
    import hashlib
    monkeypatch.setattr(trust, "latest_counts", lambda conn: None)
    sign_in(client, msal)
    text = client.get("/app/trust").text
    for name in trust.FORM_JS:
        digest = hashlib.sha256((trust.JS_DIR / name).read_bytes()).hexdigest()
        assert f'data-fp-file="{name}" data-fp-expected="{digest}"' in text
    assert "Це не незалежна перевірка" in text
    assert f'integrity="{trust.FINGERPRINT_JS_SRI}"' in text and "<script>" not in text
    js = client.get("/app/static/js/trust_fingerprint.js")  # the one script file CSP script-src 'self' needs: no CSP change
    assert js.status_code == 200 and "crypto.subtle.digest" in js.text


@pytest.mark.parametrize("scopes", [set(), {"surveys_admin", "surveys_hr", "surveys_key_holder"}])
def test_nav_entry_is_a_link_for_everyone(scopes):
    items = [i for g in nav_groups(scopes, "/app/trust") for i in g["items"] if i["label"] == "Як захищена анонімність"]
    assert items == [{"label": "Як захищена анонімність", "href": "/app/trust", "icon": "shield", "on": True}]


def test_landing_banner_links_to_the_page(client, msal):
    sign_in(client, msal)
    assert 'href="/app/trust"' in client.get("/app/").text


# rule: K16
def test_trust_page_publishes_the_hash_of_the_holder_page_scripts_as_served(client, msal, monkeypatch):
    import hashlib
    monkeypatch.setattr(trust, "latest_counts", lambda conn: None)
    sign_in(client, msal)
    text = client.get("/app/trust").text
    js_dir = trust.Path(trust.__file__).resolve().parent.parent / "static" / "js"
    for name in ("holder_key.js", "unlock.js"):
        assert hashlib.sha256((js_dir / name).read_bytes()).hexdigest() in text


# rules: K16, K8
def test_a_holder_key_older_than_a_year_gets_the_rotation_reminder():
    from datetime import datetime, timedelta, timezone
    from veilback.web import holders
    now = datetime(2026, 12, 17, tzinfo=timezone.utc)
    assert holders.rotation_due(now - timedelta(days=366), now) is not None
    assert holders.rotation_due(now - timedelta(days=365), now) is None and holders.rotation_due(None, now) is None


# rule: C4 (K14, U3-L): the counts say why
def test_trust_page_names_the_reason_an_abandoned_cycle_was_abandoned(client, msal, monkeypatch):
    monkeypatch.setattr(trust, "latest_counts", lambda conn: {
        "cycle_name": "H2", "issued": 3, "received": 2, "destroyed": 2, "abandon_reason": "holder_leak"})
    sign_in(client, msal)
    assert "двоє тримачів повідомили про витік" in client.get("/app/trust").text


# GL#106.3: the page states the real limits, not an absolute admin claim
def test_trust_page_states_the_real_limits_of_the_admin_and_the_ballot_profile(client, msal, monkeypatch):
    monkeypatch.setattr(trust, "latest_counts", lambda conn: None)
    sign_in(client, msal)
    text = client.get("/app/trust").text
    assert "адміністратор порталу сам прочитати відповіді не може" not in text and "(RFC 9474)" not in text
    assert "двох тримачів" in text and "цілий ключ" in text and "памʼяті" in text  # quorum, whole key in memory
    assert "draft-irtf-cfrg-partially-blind-rsa" in text and "Незалежної криптографічної перевірки немає" in text
    assert "локальні сліди" in text  # browser traces remain


def test_the_trust_page_states_the_small_group_rule_and_the_missing_audit(client, msal, monkeypatch):
    monkeypatch.setattr(trust, "latest_counts", lambda conn: None)
    sign_in(client, msal)
    monkeypatch.setattr(client.app.state, "run_mode", "real", raising=False)
    assert "аудит безпеки" not in client.get("/app/trust").text
    monkeypatch.setattr(client.app.state, "run_mode", "test", raising=False)
    text = client.get("/app/trust").text
    assert "Якщо відповіло менше ніж 3 колеги або підлеглі, їхніх оцінок і коментарів не бачить ніхто." in text
    assert "тест · аудит безпеки ще не пройдено" in text
