"""Finds the host's port implementations at run time (surveys-split slice 1). The host module name comes from the env
var `SURVEYS_ADAPTERS_MODULE`; unset, the neutral `veilback.core.default_adapters` is used (it supplies no real
directory, grants or notifier). It is a string looked up lazily, never an import, so generic surveys code stays free
of host imports. The module must expose `directory_source()`, `grants_provider()` and `notifier()`; it may add
`branding()` and `protocol_namespace()`."""
import importlib
import os

from veilback.core.branding import DEFAULT, Branding
from veilback.core.protocol import DEFAULT_NAMESPACE
from veilback.core.ports import DirectorySource, GrantsProvider, Notifier

DEFAULT_MODULE = "veilback.core.default_adapters"


def _adapters():
    return importlib.import_module(os.environ.get("SURVEYS_ADAPTERS_MODULE") or DEFAULT_MODULE)


def directory_source() -> DirectorySource:
    return _adapters().directory_source()


def grants_provider() -> GrantsProvider:
    return _adapters().grants_provider()


def notifier() -> Notifier:
    return _adapters().notifier()


def protocol_namespace() -> str:
    """The deployment's crypto label namespace (`veilback/core/protocol.py`), or the core default `veilback`."""
    fn = getattr(_adapters(), "protocol_namespace", None)
    return fn() if fn else DEFAULT_NAMESPACE


def branding() -> Branding:
    """The host's overlay, or the neutral Veilback default when the adapters module defines none."""
    fn = getattr(_adapters(), "branding", None)
    return fn() if fn else DEFAULT


def holder_key_label_prefix() -> str:
    """Prefix of the holder-key MAC / retire-proof derivation labels: `<prefix>/surveys/holder_key/mac/v1`. The host may
    return its own (a deployment that already stored MACs keeps its bytes); the core default is `veilback`."""
    fn = getattr(_adapters(), "holder_key_label_prefix", None)
    return fn() if fn else "veilback"
