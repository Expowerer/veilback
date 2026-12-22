"""A double click creates one thing. The same person creating the same thing by the same name again within a few seconds
gets the first one back. In the process memory on purpose: names stay free to repeat later, no constraint, no column."""
import threading
import time

WINDOW_SECONDS = 5.0


class Once:
    def __init__(self, window: float = WINDOW_SECONDS, clock=time.monotonic):
        self.window, self.clock = window, clock
        self._lock = threading.Lock()
        self._made: dict = {}

    def __call__(self, key, make):
        """`make()` unless `key` was made within the window. A `make` that raises is not remembered. The lock is held
        while making, so two requests at the same moment wait for one another."""
        with self._lock:
            now = self.clock()
            self._made = {k: v for k, v in self._made.items() if now - v[1] < self.window}
            if key not in self._made:
                value = make()
                self._made[key] = (value, self.clock())
            return self._made[key][0]
