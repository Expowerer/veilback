import pytest


@pytest.fixture(autouse=True)
def _neutral_adapters(monkeypatch):
    """The package tests run against the neutral default adapters, whatever the host environment sets."""
    monkeypatch.delenv("SURVEYS_ADAPTERS_MODULE", raising=False)
