"""With no host adapters module configured the package supplies no directory, grants or notifier and says how to wire one."""
import pytest

from veilback.core import default_adapters, wiring


def test_default_module_is_neutral_and_the_ports_fail_loudly():
    assert wiring.DEFAULT_MODULE == "veilback.core.default_adapters"
    for port in (wiring.directory_source, wiring.grants_provider, wiring.notifier):
        with pytest.raises(default_adapters.AdaptersNotConfigured, match="SURVEYS_ADAPTERS_MODULE"):
            port()
    assert wiring.protocol_namespace() == "veilback" and wiring.holder_key_label_prefix() == "veilback"
