"""A launch makes the signing keys and can take minutes, longer than a proxy waits for an answer. It runs in its own
thread with its own connection: a short launch still answers in the same request, a long one goes on after it and the
page asks for its state. The state lives in this process only: after a restart the launch is rolled back by the
database, the cycle is still a draft and the page offers the launch again."""
import asyncio
import logging
import threading
from concurrent.futures import Future

from veilback.i18n import tr

log = logging.getLogger(__name__)
WAIT_SECONDS = 10.0  # well under the usual 60 s of a proxy
FAILED = "Запуск не вдався, цикл лишився чернеткою. Спробуйте ще раз; якщо повториться, повідомте адміністратора сервера."

_lock = threading.Lock()
_running: set[str] = set()
_failed: dict[str, str] = {}  # the reason of the last launch that ended after its request, until the next try


def is_running(key) -> bool:
    with _lock:
        return str(key) in _running


def failure(key) -> str | None:
    with _lock:
        reason = _failed.get(str(key))
    return tr(reason) if reason else None  # kept as written: the launch thread has no request language


async def run(key, connect, launch) -> bool:
    """Call `launch(conn)` in a thread. True = it finished within WAIT_SECONDS (its exception is raised here);
    False = it is still running (also when an earlier click started it), so show the page of `is_running`."""
    key = str(key)
    with _lock:
        if key in _running:
            return False
        _running.add(key)
        _failed.pop(key, None)
    done: Future = Future()

    def work():
        error = None
        try:
            with connect() as conn:
                launch(conn)
        except Exception as exc:
            error = exc
            log.error("launch failed: %s", type(exc).__name__)  # the text may name a person
        with _lock:
            _running.discard(key)
            if error is not None:
                _failed[key] = getattr(error, "message", None) or FAILED
        if error is None:
            done.set_result(None)
        else:
            done.set_exception(error)

    try:
        threading.Thread(target=work, name="launch", daemon=True).start()
    except RuntimeError:  # no thread: nothing runs, so the next click may try again
        with _lock:
            _running.discard(key)
        raise
    waiter = asyncio.wrap_future(done)
    finished, _ = await asyncio.wait({waiter}, timeout=WAIT_SECONDS)
    if not finished:
        waiter.add_done_callback(lambda f: f.cancelled() or f.exception())  # read, so asyncio does not warn
        return False
    with _lock:
        _failed.pop(key, None)  # the caller shows it now
    waiter.result()
    return True
