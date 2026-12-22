"""A launch longer than a proxy's patience: the request answers at once, the launch goes on in its own thread with its own
connection, and the page shows it running, done or failed. Fake repo, no database (`env` is the launch screen's own)."""
import threading
import time

import pytest

from test_surveys_launch import PICKS, env  # noqa: F401  (fixture)
from veilback.web import holders, launch_jobs


@pytest.fixture
def slow(env, monkeypatch):  # noqa: F811
    """The launch waits for `go`; the request waits for it only a moment."""
    client, cycles, _calls, sign_in = env
    go, started = threading.Event(), []

    def launch(conn, *args):
        started.append(conn)
        assert go.wait(20)
        if slow_error:
            raise slow_error[0]
        cycles.cycle["status"] = "launched"
    slow_error = []
    monkeypatch.setattr(holders, "launch", launch)
    monkeypatch.setattr(launch_jobs, "WAIT_SECONDS", 0.05)
    csrf = sign_in("admin@x.test")
    cid = cycles.cycle["id"]
    url = f"/app/admin/cycles/{cid}/launch"
    yield client, cid, url, {"csrf": csrf, **PICKS}, go, started, slow_error
    go.set()
    finish(cid)


def finish(cid):
    end = time.monotonic() + 20
    while launch_jobs.is_running(cid) and time.monotonic() < end:
        time.sleep(0.01)
    assert not launch_jobs.is_running(cid)


def test_a_long_launch_answers_at_once_and_the_page_waits_for_it(slow):
    client, cid, url, data, go, started, _ = slow
    r = client.post(url, data=data)
    assert r.status_code == 303 and r.headers["location"] == url
    page = client.get(url)
    assert page.status_code == 200 and 'id="launching"' in page.text and 'http-equiv="refresh"' in page.text
    assert 'name="holder1"' not in page.text  # nothing to press meanwhile
    go.set()
    finish(cid)
    done = client.get(url).text
    assert "Цикл запущено" in done and 'http-equiv="refresh"' not in done


def test_a_second_click_does_not_start_a_second_launch(slow):
    client, cid, url, data, go, started, _ = slow
    client.post(url, data=data)
    r = client.post(url, data=data)
    assert r.status_code == 303 and r.headers["location"] == url and len(started) == 1


@pytest.mark.parametrize("error,shown", [(holders.Refused("Причина відмови.", 409), "Причина відмови."),
                                         (RuntimeError("secret detail"), launch_jobs.FAILED)])
def test_a_launch_that_fails_later_is_told_on_the_page_and_can_be_tried_again(slow, error, shown):
    client, cid, url, data, go, started, slow_error = slow
    slow_error.append(error)
    client.post(url, data=data)
    go.set()
    finish(cid)
    page = client.get(url).text
    assert shown in page and "secret detail" not in page and 'name="holder1"' in page and 'http-equiv="refresh"' not in page
    slow_error.clear()
    client.post(url, data=data)
    finish(cid)
    assert len(started) == 2 and launch_jobs.failure(cid) is None and "Цикл запущено" in client.get(url).text


def test_a_short_launch_still_answers_with_its_own_result(slow, monkeypatch):
    client, cid, url, data, go, started, slow_error = slow
    monkeypatch.setattr(launch_jobs, "WAIT_SECONDS", 20)
    go.set()
    slow_error.append(holders.Refused("Причина відмови.", 409))
    r = client.post(url, data=data)
    assert r.status_code == 409 and "Причина відмови." in r.text and launch_jobs.failure(cid) is None
