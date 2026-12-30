"""Surveys notification rules, pure part (RULES block X)."""
from datetime import datetime, timezone

from veilback.core import notify as n


def utc(*a):
    return datetime(*a, tzinfo=timezone.utc)


# rule: X5
def test_deadline_slots_are_t_minus_2_and_1_and_a_weekend_moves_to_friday():
    assert n.reminder_slots(utc(2026, 12, 23, 15, 0)) == ["2026-12-21", "2026-12-22"]  # Wed deadline: Mon, Tue
    assert n.reminder_slots(utc(2026, 12, 21, 15, 0)) == ["2026-12-18"]  # Mon deadline: Sat, Sun -> Fri, one slot


# rule: X5
def test_slot_is_due_from_ten_kyiv_until_the_end_of_its_day():
    assert not n.slot_is_due("2026-12-21", utc(2026, 12, 21, 7, 59))  # 09:59 Kyiv (UTC+2)
    assert n.slot_is_due("2026-12-21", utc(2026, 12, 21, 8, 0))
    assert not n.slot_is_due("2026-12-21", utc(2026, 12, 22, 8, 0))
    assert n.slot_expired("2026-12-21", utc(2026, 12, 22, 8, 0))


# rule: X7
def test_next_slot_is_the_next_ten_oclock_on_a_workday():
    assert n.next_slot(utc(2026, 12, 17, 7, 0)) == "2026-12-17"  # Thu 09:00 Kyiv, before the slot
    assert n.next_slot(utc(2026, 12, 17, 9, 0)) == "2026-12-18"  # Thu 11:00 Kyiv
    assert n.next_slot(utc(2026, 12, 18, 9, 0)) == "2026-12-21"  # Fri after the slot -> Monday


# rule: X3
def test_one_shot_retries_stop_at_five_and_a_reminder_never_retries_past_its_day():
    now = utc(2026, 12, 21, 9, 0)
    assert n.retry_status(n.LAUNCHED, 4, n.ONE_SHOT_SLOT, now) == "pending"
    assert n.retry_status(n.LAUNCHED, 5, n.ONE_SHOT_SLOT, now) == "failed"
    assert n.retry_status(n.DEADLINE_NEAR, 1, "2026-12-21", now) == "pending"
    assert n.retry_status(n.DEADLINE_NEAR, 1, "2026-12-20", now) == "failed"


# rule: X4
def test_texts_carry_only_the_cycle_name_and_the_link():
    for kind in n.KINDS:
        if kind == n.REMINDER_ADMIN:
            continue  # only inside a letter: test_surveys_reminder_plan.py
        subject, text = n.render(kind, "Q4 360\n  review", "https://surveys.example/app")
        assert "Q4 360 review" in subject + text and "https://surveys.example/app" in text
        assert "\n" not in subject and "{" not in subject + text
    assert "нічого не робіть" in n.render(n.REMINDER_MANUAL, "c", "l")[1]  # X2: sent to everyone, so says so


def test_recipients_are_lowercased_deduplicated_and_junk_is_dropped():
    assert n.clean_recipients(["A@x.test", "a@x.test ", "", None, "bad", "a b@x.test", "@x.test"]) == ["a@x.test"]
    assert n.parse_allowlist("A@x.test; b@x.test,") == frozenset({"a@x.test", "b@x.test"})


# rule: X4
def test_a_real_launch_mail_says_where_the_code_is_and_that_it_carries_none():
    plain = n.render(n.LAUNCHED, "Q4", "https://s.example/app/")
    subject, text = n.render(n.LAUNCHED, "Q4", "https://s.example/app/", True, " загальний\n канал {x} ")
    assert (subject, text.startswith(plain[1])) == (plain[0], True) and "тут: загальний канал {x}." in text
    assert "для всіх працівників." in n.render(n.LAUNCHED, "Q4", "l", True, "")[1]
    assert "#" not in text and "k=" not in text
    assert n.render(n.CLOSED, "Q4", "l", True, "place") == n.render(n.CLOSED, "Q4", "l")  # only the launch mail
    assert n.render(n.LAUNCHED, "Q4", "l", False, "place") == n.render(n.LAUNCHED, "Q4", "l")  # test cycles: as before


def test_a_pulse_wave_stays_a_survey_and_a_360_round_is_a_review():
    for lang, review, survey in (("uk", "оцінювання", "опитування"), ("en", "review", "survey")):
        for kind in (n.LAUNCHED, n.DEADLINE_NEAR, n.REMINDER_MANUAL, n.CLOSED):
            own = " ".join(n.render(kind, "c", "l", lang=lang)).lower()
            wave = " ".join(n.render(kind, "c", "l", lang=lang, pulse=True)).lower()
            assert review in own and survey not in own
            assert survey in wave and review not in wave
