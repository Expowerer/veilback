"""The one test-cycle predicate (RULES K10.1). A cycle counts as a test cycle when its name starts with
TEST, or when the process runs with the dev flag SURVEYS_DEV_TEST_LAUNCH (valid only on `surveys_dev`; the app and the
jobs refuse the flag elsewhere): on dev every cycle is test data. Prod and the localhost test mode have no dev flag, so
there the name rule stays as it was. Pure, no imports: shared by veilback.web and jobs/surveys."""

TEST_CYCLE_PREFIX = "TEST"


def is_test_cycle(name, dev_flag: bool = False) -> bool:
    return bool(dev_flag) or str(name).startswith(TEST_CYCLE_PREFIX)
