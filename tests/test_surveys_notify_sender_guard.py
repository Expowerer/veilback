"""Finding 643: notify sender mode `live` only on the prod surveys database."""
from veilback.jobs.notify_sender import mode_for_database


def test_live_only_on_the_prod_database_name():
    assert mode_for_database("live", "surveys") == "live"
    for db in ("surveys_dev", "surveys_restore", "postgres", "", None):
        assert mode_for_database("live", db) == "allowlist"


def test_other_modes_pass_through():
    assert mode_for_database("allowlist", "surveys_dev") == "allowlist"
    assert mode_for_database("off", "surveys_dev") == "off"
