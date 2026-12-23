"""Ports the surveys code depends on instead of the host application. Structural types only: no I/O,
no import of anything outside the standard library. A host supplies the implementations;
`veilback/core/wiring.py` finds them at run time. The master-key secret box is NOT a port: it is a self-contained
module, `veilback/core/secretbox.py`."""
from contextlib import AbstractContextManager
from typing import Any, Callable, Protocol


class DirectorySource(Protocol):
    def fetch(self) -> list[dict]:
        """The raw people records of the company directory (what `veilback.core.directory.build_directory` reads)."""


class GrantsSource(Protocol):
    def rows(self) -> list[dict]:
        """Rows `{"email", "scope"}` of the host's `surveys_*` grants, nothing else of the host's grants table."""


class GrantsProvider(Protocol):
    def open(self) -> AbstractContextManager[GrantsSource]:
        """Connect to the host's grants store (fail closed if the role is not minimal) and yield a source."""


class Notifier(Protocol):
    modes: tuple[str, ...]  # the legal SURVEYS_NOTIFY_MODE values
    # send(webhook_url, payload, *, mode, allowlist, shared_secret, dev_env) -> outcome.status. A payload with
    # "channels": ["mail", "teams"] asks for a Teams copy too; without the key it is mail only.
    send: Callable[..., Any]
    send_errors: tuple[type[Exception], ...]  # a failed try: counted, retried by the outbox rules
    blocked_errors: tuple[type[Exception], ...]  # the host's write policy refused the send: row stays pending

    def dev_env(self) -> str | None:
        """The effective environment of this process ('dev' forces live down to allowlist, X9)."""
