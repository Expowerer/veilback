"""The adapters module used when the host sets none (`SURVEYS_ADAPTERS_MODULE` unset). It supplies no real directory,
grants or notifier: those are the host's, so each factory fails loudly and says how to wire one. Branding and the
protocol namespace are deliberately absent, so `veilback.core.wiring` falls back to the neutral defaults."""


class AdaptersNotConfigured(RuntimeError):
    pass


def _missing(port: str):
    raise AdaptersNotConfigured(
        f"no {port} configured: set SURVEYS_ADAPTERS_MODULE to a module that defines directory_source(), "
        "grants_provider() and notifier() (see veilback.core.ports)")


def directory_source():
    _missing("directory source")


def grants_provider():
    _missing("grants provider")


def notifier():
    _missing("notifier")
